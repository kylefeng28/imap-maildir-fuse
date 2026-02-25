#!/usr/bin/env python3
import errno
import stat
from datetime import datetime
import time
import socket
import os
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
        self.header_cache = {} # folder -> uid -> message_data
        self.message_cache = {} # folder -> uid -> message_data
        self.maildir_id_mapping = {} # folder -> maidir_id -> uid
        self.fd = 0
        self.hostname = socket.gethostname()
        self.pid = os.getpid()

        # Load from cache if exists
        import json
        with open('cache.json', 'r') as f:
            folders = json.load(f)
            self.folders = folders

        # Initialize with INBOX
        self._refresh_folder('INBOX')

        # with open('cache_new.json', 'w') as f:
        #     json.dump(self.folders, f)

        print('Ready')

    def _make_maildir_filename(self, uid, timestamp):
        """Generate maildir-compliant filename"""
        return f"{int(timestamp)}_1.{self.pid}.{self.hostname}.{uid}:2,"

    def _select_folder(self, folder):
        if folder != self.selected_folder:
            self.imap.select_folder(folder, readonly=True)
            self.selected_folder = folder

    def _refresh_folder(self, folder):
        """Fetch UIDs for a folder"""

        self.header_cache[folder] = {}
        self.message_cache[folder] = {}
        self.maildir_id_mapping[folder] = {}

        self._select_folder(folder)

        print("Fetching UIDs from server...")
        uids = self.imap.search('ALL')
        print(uids)
        for uid in uids:
            if str(uid) not in self.folders[folder]:
                self.folders[folder][str(uid)] = {}
            attrs = self.folders[folder][str(uid)]
            attrs['status'] = CUR

        REQUEST_PART, RESPONSE_PART = ('BODY.PEEK[HEADER]', b'BODY[HEADER]')
        print("Fetching headers from server...")
        fetch_data = self.imap.fetch('1:*', ['RFC822.SIZE', 'INTERNALDATE', REQUEST_PART])
        for uid, data in fetch_data.items():
            attrs = self.folders[folder][str(uid)]
            attrs['size'] = data[b'RFC822.SIZE']
            timestamp = attrs['timestamp'] = data[b'INTERNALDATE'].timestamp()
            maildir_id = attrs['maildir_id'] = self._make_maildir_filename(uid, timestamp)
            self.maildir_id_mapping[folder][maildir_id] = str(uid)

            self.header_cache[folder][str(uid)] = data[RESPONSE_PART]

    # def _fetch_message_size(self, folder, uid):
    #     """Lazy fetch message size when accessed"""
    #     if 'size' not in self.folders[folder][uid]:
    #         items = self.imap.fetch(uid, 'RFC822.SIZE').items()
    #         for _, data in items:
    #             self.folders[folder][uid]['size'] = data[b'RFC822.SIZE']
    #     return self.folders[folder][uid]['size']

    def _fetch_message(self, folder, uid, size, offset):
        REQUEST_PART, RESPONSE_PART = ('BODY.PEEK[]', b'BODY[]')
        """Lazy fetch message body when accessed"""
        if uid not in self.header_cache[folder]:
            print(f'{uid} not present in cache, fetching...')
            self._select_folder(folder)
            items = self.imap.fetch(uid, [REQUEST_PART]).items()
            for _, message_data in items:
                print(message_data)
                self.header_cache[folder][uid] = message_data[RESPONSE_PART]
        return self.header_cache[folder].get(uid, b'')

    def _parse_path(self, path):
        """Parse path into components: folder, subdir (cur|new|tmp), filename"""
        parts = [p for p in path.split('/') if p]
        if not parts:
            return None, None, None
        folder = parts[0]
        subdir = parts[1] if len(parts) > 1 else None
        filename = parts[2] if len(parts) > 2 else None

        # Extract UID from maildir filename if present
        if folder in self.maildir_id_mapping and filename:
            uid = self.maildir_id_mapping[folder].get(filename) or filename
        else:
            uid = None

        return folder, subdir, uid

    def getattr(self, path, fh=None):
        st = dict(st_nlink=1, st_ctime=time.time(), st_mtime=time.time(), st_atime=time.time())

        folder, subdir, uid = self._parse_path(path)
        # print(f'getattr(): {folder}, {subdir}, {uid}')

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
            attrs = self.folders[folder][uid]
            st['st_ctime'] = attrs['timestamp']
            st['st_mode'] = stat.S_IFREG | 0o444
            st['st_size'] = attrs['size']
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
            # List messages as files with maildir filenames
            if folder in self.folders:
                for uid, attrs in self.folders[folder].items():
                    if attrs['status'] == subdir:
                        yield attrs['maildir_id']

    def open(self, path, flags):
        folder, subdir, uid = self._parse_path(path)
        print(f'open() on {folder}, {subdir}, {uid}')
        if not (folder and subdir and uid):
            raise FuseOSError(errno.EACCES)
        self.fd += 1
        return self.fd

    def read(self, path, size, offset, fh):
        folder, subdir, uid = self._parse_path(path)
        print(f'read({path}, {size}, {offset}, {fh}) on {folder}, {subdir}, {uid}')
        if not (folder and subdir and uid):
            raise FuseOSError(errno.ENOENT)

        data = self._fetch_message(folder, uid, size, offset)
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
