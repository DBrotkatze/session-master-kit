"""Reports of the operating system about changes below a folder: inotify (Linux) and FSEvents (macOS), without a program or a package.

platform_compat.tree_changes() gives a watch or None. A watch only says "nothing was reported since the last question": reports can be
lost, and changes made on another machine or below a link never come. Who skips work for it still does all of it at a fixed time."""
import ctypes
import errno
import os
import struct
import threading
import time


def _parts(path, root):
	"""The folder names of PATH below ROOT, None when it is not below it."""
	if path != root and not path.startswith(root + "/"):
		return None
	return [part for part in path[len(root):].split("/") if part]


class Inotify:
	"""One watch per folder. A new or moved-in folder is watched before it is listed, so nothing falls between."""
	# modify, attributes, moved from, moved to, create, delete, folder deleted, folder moved; only folders, links are not followed
	WANTED = 0x2 | 0x4 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800 | 0x01000000 | 0x02000000
	ENTERED, OVERFLOW, IGNORED, SELF, FOLDER = 0x80 | 0x100, 0x4000, 0x8000, 0x400 | 0x800, 0x40000000

	def __init__(self, root, skip):
		self.root, self.skip, self.folders = root, skip, {}
		self.lib = ctypes.CDLL(None, use_errno=True)
		self.fd = self.lib.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
		if self.fd < 0:
			raise OSError(ctypes.get_errno(), "inotify_init1")
		try:
			self._add(root)
			if not self.folders:
				raise OSError(errno.ENOENT, root)
		except BaseException:
			self.close()
			raise

	def _add(self, top):
		todo = [top]
		while todo:
			folder = todo.pop()
			number = self.lib.inotify_add_watch(self.fd, os.fsencode(folder), self.WANTED)
			if number < 0:
				if ctypes.get_errno() in (errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.ELOOP):	# gone, a link, or not readable for the index either
					continue
				raise OSError(ctypes.get_errno(), folder)	# no watch left
			self.folders[number] = folder
			try:
				with os.scandir(folder) as found:
					todo += [entry.path for entry in found if entry.name not in self.skip and entry.is_dir(follow_symlinks=False)]
			except OSError:
				pass	# gone meanwhile

	def changed(self, _since=None):
		"""True when something was reported since the last call; OSError = the watch is of no use any more."""
		found = False
		while True:
			try:
				data = os.read(self.fd, 1 << 16)
			except BlockingIOError:
				return found
			at = 0
			while at < len(data):
				number, mask, _cookie, length = struct.unpack_from("iIII", data, at)
				name = os.fsdecode(data[at + 16:at + 16 + length].rstrip(b"\0"))
				at += 16 + length
				if mask & self.OVERFLOW:
					raise OSError(errno.EOVERFLOW, "reports were lost")
				folder = self.folders.pop(number, None) if mask & self.IGNORED else self.folders.get(number)
				if folder == self.root and mask & (self.SELF | self.IGNORED):
					raise OSError(errno.ENOENT, folder)
				if mask & self.IGNORED or name in self.skip:
					continue
				found = True
				if folder and mask & self.FOLDER and mask & self.ENTERED:
					self._add(os.path.join(folder, name))

	def close(self):
		if self.fd >= 0:
			os.close(self.fd)
			self.fd = -1


class FSEvents:
	"""One stream per project folder. The system names the changed folder; its reports are fetched at each question."""
	WATCH_ROOT, HISTORY_DONE = 0x4, 0x10
	LATENCY = 5.0	# seconds the system may collect reports: changed() does not wait for them, it asks for all
	SETTLE = 0.1	# a change needs some 12 ms to reach the system's service; one that needs more than this is reported to the next question

	def __init__(self, root, skip):
		self.root, self.skip, self.lock, self.found, self.lost, self.stream = root, skip, threading.Lock(), False, False, None
		self.lib = lib = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
		self.system = ctypes.CDLL(None)
		p = ctypes.c_void_p
		for name, result, args in (
			("CFStringCreateWithFileSystemRepresentation", p, (p, ctypes.c_char_p)), ("CFArrayCreate", p, (p, p, ctypes.c_long, p)), ("CFRelease", None, (p,)),
			("FSEventStreamCreate", p, (p, p, p, p, ctypes.c_uint64, ctypes.c_double, ctypes.c_uint32)), ("FSEventStreamStart", ctypes.c_bool, (p,)),
			("FSEventStreamSetDispatchQueue", None, (p, p)), ("FSEventStreamFlushSync", None, (p,)), ("FSEventStreamStop", None, (p,)),
			("FSEventStreamInvalidate", None, (p,)), ("FSEventStreamRelease", None, (p,))):
			call = getattr(lib, name)
			call.restype, call.argtypes = result, args
		self.system.dispatch_queue_create.restype, self.system.dispatch_queue_create.argtypes = p, (ctypes.c_char_p, p)
		self.system.dispatch_release.restype, self.system.dispatch_release.argtypes = None, (p,)
		# kept with the watch: the system calls it from a thread of its own
		self.callback = ctypes.CFUNCTYPE(None, p, p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_uint32), p)(self._told)
		text = lib.CFStringCreateWithFileSystemRepresentation(None, os.fsencode(root))
		names = lib.CFArrayCreate(None, ctypes.byref(p(text)), 1, None)
		self.stream = lib.FSEventStreamCreate(None, self.callback, None, names, 0xFFFFFFFFFFFFFFFF, self.LATENCY, self.WATCH_ROOT)	# from now on
		lib.CFRelease(names)
		lib.CFRelease(text)
		if not self.stream:
			raise OSError(errno.EIO, "FSEventStreamCreate")
		self.queue = self.system.dispatch_queue_create(b"smk.tree-changes", None)
		lib.FSEventStreamSetDispatchQueue(self.stream, self.queue)
		self.started = lib.FSEventStreamStart(self.stream)
		if not self.started:
			self.close()
			raise OSError(errno.EIO, "FSEventStreamStart")

	def _told(self, _stream, _info, count, paths, flags, _ids):
		"""Any flag but the end of the history (lost reports, a moved root, a mounted disk) makes the watch useless."""
		with self.lock:
			for at in range(count):
				if flags[at] & ~self.HISTORY_DONE:
					self.lost = True
				names = _parts(os.fsdecode(paths[at]).rstrip("/"), self.root)
				if names is None or not self.skip.intersection(names):
					self.found = True

	def changed(self, since=None):
		"""True when something was reported since the last call; OSError = the watch is of no use any more. SINCE (time.monotonic()): changes
		up to then are enough, so that the watches of one round share the time to settle."""
		now = time.monotonic()
		end = max(now + 0.02, (now if since is None else since) + self.SETTLE)
		while True:	# one request fetches only what the service holds already
			self.lib.FSEventStreamFlushSync(self.stream)
			if self.found or self.lost or time.monotonic() >= end:
				break
			time.sleep(0.01)
		with self.lock:
			found, self.found = self.found, False
			if self.lost:
				raise OSError(errno.EOVERFLOW, "reports were lost")
		return found

	def close(self):
		if self.stream:
			if self.started:
				self.lib.FSEventStreamStop(self.stream)
			self.lib.FSEventStreamInvalidate(self.stream)
			self.lib.FSEventStreamRelease(self.stream)
			self.system.dispatch_release(self.queue)
			self.stream = None
