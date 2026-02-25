#!/usr/bin/env python3
import errno
import stat
import time
from fuse import FUSE, FuseOSError, Operations, LoggingMixIn
from imapclient import IMAPClient
from collections import defaultdict

CUR = 'cur'
NEW = 'new'
TMP = 'tmp'
MAILDIR_CUR_NEW_TMP = [CUR, NEW, TMP]

class IMAPMaildirFS(LoggingMixIn, Operations):
    def __init__(self, host, port, user, password):
        print('Connecting...')
        self.imap = IMAPClient(host, port=port, ssl=True)
        print('Connected, logging in')
        self.imap.login(user, password)

        self.selected_folder = None
        self.folders = {} # folder -> uid -> attributes
        self.message_cache = {} # folder -> uid -> message_data
        self.fd = 0

        # Load from cache if exists
        import json
        with open('cache.json', 'r') as f:
            folders = json.load(f)
            self.folders = folders

        # Initialize with INBOX
        self._refresh_folder('INBOX')
        print('Ready')

    def _select_folder(self, folder):
        if folder != self.selected_folder:
            self.imap.select_folder(folder, readonly=True)
            self.selected_folder = folder

    def _refresh_folder(self, folder):
        """Fetch UIDs for a folder"""
        self._select_folder(folder)
        uids = self.imap.search('ALL')
        print(uids)
        for uid in uids:
            if str(uid) not in self.folders[folder]:
                self.folders[folder][str(uid)] = {}
            self.folders[folder][str(uid)]['status'] = CUR
        self.message_cache[folder] = {}

        # fetch_data = self.imap.fetch('1:*', 'RFC822.SIZE')
        # for uid, data in fetch_data.items():
        #     attributes = {}
        #     attributes['size'] = data[b'RFC822.SIZE']
        #     self.folders[folder][str(uid)] = attributes

    # def _fetch_message_size(self, folder, uid):
    #     """Lazy fetch message size when accessed"""
    #     if 'size' not in self.folders[folder][uid]:
    #         items = self.imap.fetch(uid, 'RFC822.SIZE').items()
    #         for _, data in items:
    #             self.folders[folder][uid]['size'] = data[b'RFC822.SIZE']
    #     return self.folders[folder][uid]['size']

    def _fetch_message(self, folder, uid):
        """Lazy fetch message body when accessed"""
        if uid not in self.message_cache[folder]:
            self._select_folder(folder)
            items = self.imap.fetch(uid, ['BODY.PEEK[]']).items()
            for _, message_data in items:
                print(message_data)
                self.message_cache[folder][uid] = message_data[b'BODY[]']
        return self.message_cache[folder].get(uid, b'')

    def _parse_path(self, path):
        """Parse path into components: folder, subdir (cur|new|tmp), uid"""
        parts = [p for p in path.split('/') if p]
        if not parts:
            return None, None, None
        folder = parts[0]
        subdir = parts[1] if len(parts) > 1 else None
        uid = parts[2] if len(parts) > 2 else None
        return folder, subdir, uid

    def getattr(self, path, fh=None):
        st = dict(st_nlink=1, st_ctime=time.time(), st_mtime=time.time(), st_atime=time.time())

        folder, subdir, uid = self._parse_path(path)

        is_folder = False
        if path == '/':
            is_folder = True

        if folder and not subdir:
            # Folder directory (e.g., /INBOX)
            if folder not in self.folders:
                raise FuseOSError(errno.ENOENT)
            is_folder = True

        if folder and subdir and not uid:
            # Maildir subdirectory (cur|new|tmp)
            if subdir not in MAILDIR_CUR_NEW_TMP:
                raise FuseOSError(errno.ENOENT)
            is_folder = True

        if is_folder:
            st['st_mode'] = stat.S_IFDIR | 0o755
            return st

        if folder and subdir and uid:
            # Message file
            if folder not in self.folders or uid not in self.folders[folder]:
                raise FuseOSError(errno.ENOENT)
            # Size will be determined on read
            st['st_mode'] = stat.S_IFREG | 0o444
            st['st_size'] = self.folders[folder][uid]['size']
            # st['st_size'] = self._fetch_message_size(folder, uid)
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
            for f in MAILDIR_CUR_NEW_TMP:
                yield f
        elif folder and subdir:
            # List messages as files
            if folder in self.folders:
                for uid, attrs in self.folders[folder].items():
                    if attrs['status'] == subdir:
                        yield uid

    def open(self, path, flags):
        folder, subdir, uid = self._parse_path(path)
        print(f'open() on {folder}, {subdir}, {uid}')
        if not (folder and subdir and uid):
            raise FuseOSError(errno.EACCES)
        self.fd += 1
        return self.fd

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
