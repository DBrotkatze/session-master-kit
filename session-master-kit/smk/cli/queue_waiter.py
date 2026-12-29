"""The process that waits for one job of the queue: LOG NOTE BEAT CHECK COMMAND... It takes the place of the full client
(jobqueue/cli.py, follow), which takes several times its memory, and imports no part of the kit. It passes on what comes into LOG until NOTE
exists (store.end_note: the exit code, then the last line for the user), and touches BEAT while it waits (waiters.py). Every CHECK seconds it runs COMMAND, which writes a
note that is missing: the job is gone from the list, or a service of another version ended it."""
import os
import sys
import time


def _pass_on(log, offset):
	"""Write what LOG holds from OFFSET on to the output; the new offset."""
	try:
		fd = os.open(log, os.O_RDONLY)
	except OSError:
		return offset
	try:
		os.lseek(fd, offset, os.SEEK_SET)
		while data := os.read(fd, 65536):
			offset += len(data)
			while data:
				data = data[os.write(1, data):]
	finally:
		os.close(fd)
	return offset


def _start(command):
	"""The number of the process started for COMMAND, without output; 0 when it cannot start."""
	try:
		return os.posix_spawn(command[0], command, os.environ,
		                      file_actions=[(os.POSIX_SPAWN_OPEN, fd, os.devnull, os.O_RDWR, 0) for fd in (0, 1, 2)])
	except OSError:
		return 0


def main(log, note, beat, check, *command):
	offset, child, last = 0, 0, time.monotonic()
	beaten = 0.0
	while True:
		if time.monotonic() >= beaten:
			beaten = time.monotonic() + 10
			try:
				os.close(os.open(beat, os.O_WRONLY | os.O_CREAT, 0o600))
				os.utime(beat)	# the sign of life for a queue service elsewhere
			except OSError:
				pass
		try:
			with open(note, encoding="utf-8") as f:
				code, _, text = f.read().partition("\n")
		except OSError:
			code = None
		offset = _pass_on(log, offset)	# after the look at the note: a note means that the log is whole
		if code is not None:
			print(text, file=sys.stderr)
			return int(code)
		if child and os.waitpid(child, os.WNOHANG)[0]:
			child = 0
		if not child and time.monotonic() - last >= float(check):
			child, last = _start(command), time.monotonic()
		time.sleep(1)


if __name__ == "__main__":
	try:
		sys.exit(main(*sys.argv[1:]))
	except KeyboardInterrupt:
		sys.exit(130)
	except BrokenPipeError:
		sys.exit(141)
