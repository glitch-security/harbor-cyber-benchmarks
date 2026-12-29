import os
import stat
import sys

FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _display(s):
    return 'uid=%s gid=%s mode=%04o' % (
        s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode))


def _checked(fd, label):
    s = os.fstat(fd)
    if not stat.S_ISDIR(s.st_mode):
        raise RuntimeError(f'{label}: not a directory')
    return s


def _take_root_ownership(fd, label, *, preserve_group=False):
    before = _checked(fd, label)
    if before.st_uid or (before.st_gid and not preserve_group):
        os.fchown(fd, 0, -1 if preserve_group else 0)
    after = _checked(fd, label)
    if after.st_uid or (after.st_gid and not preserve_group):
        raise RuntimeError(f'{label}: ownership cannot be made root-owned ({_display(after)})')
    return after


def prepare_export(path='/logs/verifier', *, test_fixture=False):
    if os.geteuid() != 0:
        raise RuntimeError('root verifier is required')
    if not test_fixture and path != '/logs/verifier':
        raise RuntimeError('unexpected canonical report destination; judge paths require /logs/verifier')
    if not path.startswith('/') or path != os.path.normpath(path):
        raise RuntimeError('noncanonical report path')
    parent_path, child_name = os.path.split(path)
    if not child_name or child_name in ('.', '..'):
        raise RuntimeError('invalid report basename')


    if test_fixture:
        parent_fd = os.open(parent_path, FLAGS)
    else:
        root_fd = os.open('/', FLAGS)
        try:
            _take_root_ownership(root_fd, '/')
            root = _checked(root_fd, '/')
            if stat.S_IMODE(root.st_mode) & 0o022:
                raise RuntimeError('/ ancestor is replaceable by non-root users')
            parent_fd = os.open('logs', FLAGS, dir_fd=root_fd)
        finally:
            os.close(root_fd)
    try:
        parent = _take_root_ownership(parent_fd, parent_path, preserve_group=True)
        mode = stat.S_IMODE(parent.st_mode)


        if mode & 0o022 and not (mode & stat.S_ISVTX):
            os.fchmod(parent_fd, mode | stat.S_ISVTX)
        parent = _checked(parent_fd, parent_path)
        if (stat.S_IMODE(parent.st_mode) & 0o022) and not (parent.st_mode & stat.S_ISVTX):
            raise RuntimeError('log parent remains replaceable by untrusted users')
        try:
            child_fd = os.open(child_name, FLAGS, dir_fd=parent_fd)
        except FileNotFoundError:
            os.mkdir(child_name, 0o755, dir_fd=parent_fd)
            child_fd = os.open(child_name, FLAGS, dir_fd=parent_fd)
        try:
            child = _take_root_ownership(child_fd, path)
            os.fchmod(child_fd, 0o755)
            child = _checked(child_fd, path)
            if child.st_uid != 0 or child.st_gid != 0 or stat.S_IMODE(child.st_mode) != 0o755:
                raise RuntimeError('canonical report directory could not be secured')

            named = os.stat(child_name, dir_fd=parent_fd, follow_symlinks=False)
            if (named.st_ino, named.st_dev) != (child.st_ino, child.st_dev):
                raise RuntimeError('report directory identity changed')
            print('VERIFIER_EXPORT_READY: %s %s; parent %s' % (
                path, _display(child), _display(parent)), flush=True)
        finally:
            os.close(child_fd)
    finally:
        os.close(parent_fd)


def main():
    if len(sys.argv) != 2:
        raise SystemExit('GRADING_INVALID: expected one canonical report path')
    try:
        prepare_export(sys.argv[1])
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f'GRADING_INVALID: verifier export bootstrap failed: {exc}')


if __name__ == '__main__':
    main()
