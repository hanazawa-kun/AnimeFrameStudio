"""A full episode in private process RAM, served with seekable HTTP byte ranges.
No RAM disk driver, disk staging or FFmpeg pipe seek emulation is required.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os
import re
import threading
import uuid


def available_memory():
    if os.name == 'nt':
        import ctypes
        class Status(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ('total_phys','avail_phys','total_page',
                    'avail_page','total_virtual','avail_virtual','extended')]
        s = Status(); s.length = ctypes.sizeof(s)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            return s.avail_phys
    else:
        try:
            for line in Path('/proc/meminfo').read_text().splitlines():
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) * 1024
        except OSError:
            pass
    return None


@contextmanager
def stage_episode(job, path, maximum):
    source = Path(path)
    size = source.stat().st_size
    # Leave at least 64 MiB inside the budget for encoded output and OS headroom.
    if size + 64*1024*1024 > maximum:
        raise MemoryError('Episode does not fit RAM budget. Increase Proxy RAM budget; no disk fallback is used.')
    free = available_memory()
    if free is not None and maximum + 512*1024*1024 > free:
        raise MemoryError('Insufficient available physical RAM for configured Proxy budget. Reduce budget or close other applications.')
    job.log(f'Copying complete episode to RAM: {size/(1024*1024):.1f} MiB (sequential HDD read).')
    data = bytearray(size)
    view = memoryview(data)
    try:
        with source.open('rb', buffering=0) as stream:
            offset = 0
            while offset < size:
                job.check()
                count = stream.readinto(view[offset:min(size,offset+8*1024*1024)])
                if not count:
                    raise RuntimeError('Source changed/truncated during RAM copy.')
                offset += count
                if offset % (256*1024*1024) == 0:
                    job.log(f'RAM copy: {offset/(1024*1024):.0f}/{size/(1024*1024):.0f} MiB')
            if stream.read(1):
                raise RuntimeError('Source grew during RAM copy.')
        token = '/' + uuid.uuid4().hex + source.suffix
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args):
                pass
            def do_HEAD(self):
                self.respond(False)
            def do_GET(self):
                self.respond(True)
            def respond(self, body):
                if self.path != token:
                    self.send_error(404); return
                start, end = 0, size-1
                range_header = self.headers.get('Range')
                if range_header:
                    match = re.fullmatch(r'bytes=(\d*)-(\d*)', range_header)
                    if not match or not any(match.groups()):
                        self.send_error(416); return
                    a,b = match.groups()
                    if a:
                        start = int(a); end = min(int(b),end) if b else end
                    else:
                        start = max(0,size-int(b))
                    if start > end or start >= size:
                        self.send_response(416)
                        self.send_header('Content-Range',f'bytes */{size}')
                        self.send_header('Content-Length','0'); self.end_headers(); return
                self.send_response(206 if range_header else 200)
                self.send_header('Content-Type','application/octet-stream')
                self.send_header('Accept-Ranges','bytes')
                self.send_header('Connection','close')
                self.close_connection = True
                self.send_header('Content-Length',str(end-start+1))
                if range_header:
                    self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                self.end_headers()
                if body:
                    try:
                        for pos in range(start,end+1,1024*1024):
                            if job.cancel.is_set(): break
                            self.wfile.write(view[pos:min(pos+1024*1024,end+1)])
                    except (BrokenPipeError,ConnectionResetError):
                        pass
        server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server.daemon_threads = False
        server_thread = threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.1},daemon=True)
        server_thread.start()
        try:
            job.log('RAM copy complete. All FFmpeg workers now read only the RAM episode.')
            yield f'http://127.0.0.1:{server.server_port}{token}', size
        finally:
            server.shutdown(); server.server_close(); server_thread.join()
    finally:
        view.release()
