"""One look at each folder and file per indexing round, shared by the code and the documentation index of a project.

Off (the default) every call asks the disk. `index-watch`'s batch child switches it on for one project of one round: a folder
is read once however many selections walk it, a file is looked at once, and a folder's real path is resolved once."""
import os
import stat

from smk.base import platform_compat as PC

_ON = [None]	# (folder -> listing, path -> lstat, folder -> real path)


def begin():
    _ON[0] = ({}, {}, {})


def end():
    _ON[0] = None


def lstat(path):
    """os.lstat; raises OSError."""
    cache = _ON[0]
    if cache is None:
        return os.lstat(path)
    found = cache[1].get(path)
    if found is None:
        found = cache[1][path] = os.lstat(path)
    return found


def _listing(folder):
    """(folder names, other names, names of the folders that are links) as os.walk sees FOLDER, None when it cannot be read."""
    found = _ON[0][0].get(folder)
    if found is None:
        dirs, files, links = [], [], set()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        folderish = entry.is_dir()
                    except OSError:
                        folderish = False
                    if not folderish:
                        files.append(entry.name)
                        continue
                    dirs.append(entry.name)
                    try:
                        if entry.is_symlink():
                            links.add(entry.name)
                    except OSError:
                        pass
        except OSError:
            return None
        found = _ON[0][0][folder] = (dirs, files, links)
    return found


def walk(top):
    """os.walk(TOP): top down, the caller may prune the folder list, links to folders are listed and not entered."""
    if _ON[0] is None:
        yield from os.walk(top)
        return
    stack = [top]
    while stack:
        folder = stack.pop()
        found = _listing(folder)
        if found is None:
            continue
        dirs, files = list(found[0]), list(found[1])
        yield folder, dirs, files
        head = os.path.join(folder, "")
        stack.extend(head + name for name in reversed(dirs) if name not in found[2])


def realpath(path):
    """os.path.realpath(PATH); in a round the folder of PATH is resolved once and only a link is resolved by itself."""
    cache = _ON[0]
    if cache is None or PC.is_windows():	# a junction does not show as a link in lstat
        return os.path.realpath(path)
    folder, name = os.path.split(path)
    if name in ("", ".", ".."):
        return os.path.realpath(path)
    try:
        if stat.S_ISLNK(lstat(path).st_mode):
            return os.path.realpath(path)
    except OSError:
        return os.path.realpath(path)
    real = cache[2].get(folder)
    if real is None:
        real = cache[2][folder] = os.path.realpath(folder)
    return os.path.join(real, name)
