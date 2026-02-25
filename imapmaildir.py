#!/usr/bin/env python3
import errno
import stat
import time
from fuse import FUSE, FuseOSError, Operations
from imapclient import IMAPClient
from collections import defaultdict


class IMAPMaildirFS(Operations):
    def __init__(self, host, port, user, password):
        print('Connecting...')
        self.imap = IMAPClient(host, port=port, ssl=True)
        print('Connected, logging in')
        self.imap.login(user, password)

        # Cache structure: {folder: {uid: message_data}}
        self.folders = {}
        self.message_cache = defaultdict(dict)
        # self.fd = 0

        # Initialize with INBOX
        self._refresh_folder('INBOX')

    def _refresh_folder(self, folder):
        """Fetch UIDs for a folder"""
        self.imap.select_folder(folder, readonly=True)
        uids = self.imap.search('ALL')
        print(uids)
        self.folders[folder] = [str(uid) for uid in uids]

    def _fetch_message(self, folder, uid):
        """Lazy fetch message body when accessed"""
        if uid not in self.message_cache[folder]:
            self.imap.select_folder(folder, readonly=True)
            _, data = self.imap.uid('fetch', uid, '(BODY.PEEK[])')
            if data[0]:
                self.message_cache[folder][uid] = data[0][1]
        return self.message_cache[folder].get(uid, b'')

    def _parse_path(self, path):
        """Parse path into components: folder, subdir (cur/new/tmp), uid"""
        parts = [p for p in path.split('/') if p]
        if not parts:
            return None, None, None
        folder = parts[0]
        subdir = parts[1] if len(parts) > 1 else None
        uid = parts[2] if len(parts) > 2 else None
        return folder, subdir, uid

    def getattr(self, path, fh=None):
        st = dict(st_nlink=2, st_ctime=time.time(), st_mtime=time.time(), st_atime=time.time())

        folder, subdir, uid = self._parse_path(path)

        if path == '/':
            st['st_mode'] = stat.S_IFDIR | 0o755
            return st

        if folder and not subdir:
            # Folder directory (e.g., /INBOX)
            if folder not in self.folders:
                raise FuseOSError(errno.ENOENT)
            st['st_mode'] = stat.S_IFDIR | 0o755
            return st

        if folder and subdir and not uid:
            # Maildir subdirectory (cur/new/tmp)
            if subdir not in ['cur', 'new', 'tmp']:
                raise FuseOSError(errno.ENOENT)
            st['st_mode'] = stat.S_IFDIR | 0o755
            return st

        if folder and subdir and uid:
            # Message file
            if folder not in self.folders or uid not in self.folders[folder]:
                raise FuseOSError(errno.ENOENT)
            # Size will be determined on read
            st['st_mode'] = stat.S_IFREG | 0o444
            st['st_size'] = 0
            return st

        raise FuseOSError(errno.ENOENT)

    def readdir(self, path, fh):
        yield '.'
        yield '..'

        folder, subdir, _ = self._parse_path(path)

        if path == '/':
            # List folders
            for f in self.folders:
                yield f
        elif folder and not subdir:
            # List maildir subdirectories
            yield 'cur'
            yield 'new'
            yield 'tmp'
        elif folder and subdir:
            # List messages as files
            if folder in self.folders:
                for uid in self.folders[folder]:
                    yield uid

    # def open(self, path, flags):
    #     folder, subdir, uid = self._parse_path(path)
    #     print(f'open() on {folder}, {subdir}, {uid}')
    #     if not (folder and subdir and uid):
    #     self.fd += 1
    #     return self.fd

    def read(self, path, size, offset, fh):
        folder, subdir, uid = self._parse_path(path)
        print(f'read() on {folder}, {subdir}, {uid}')
        if not (folder and subdir and uid):
            raise FuseOSError(errno.ENOENT)

        data = self._fetch_message(folder, uid)
        return data[offset:offset + size]


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('mount', help='Mount point')
    parser.add_argument('--host', required=True, help='IMAP server host')
    parser.add_argument('--port', required=True, help='IMAP server port')
    parser.add_argument('--user', required=True, help='IMAP username')
    parser.add_argument('--password', required=True, help='IMAP password')
    args = parser.parse_args()

    fs = IMAPMaildirFS(args.host, args.port, args.user, args.password)
    FUSE(fs, args.mount, foreground=True, allow_other=False)
