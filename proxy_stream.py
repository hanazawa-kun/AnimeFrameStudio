"""Full-episode RAM staging and deferred, sequential proxy publication.
FFmpeg segment commands keep the existing resize, interval and encoding recipe.
"""
from __future__ import annotations

from collections import deque
from ram_episode import stage_episode
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import uuid

import proxy_engine


def _read_exact(pipe, size):
    chunks = []
    while size:
        block = pipe.read(size)
        if not block:
            raise RuntimeError('FFmpeg produced truncated WebP output.')
        chunks.append(block)
        size -= len(block)
    return b''.join(chunks)


class RamBudget:
    def __init__(self, maximum, job, abort):
        self.maximum = maximum
        self.used = 0
        self.peak = 0
        self.condition = threading.Condition()
        self.job = job
        self.abort = abort

    def reserve(self, size):
        with self.condition:
            if self.used + size > self.maximum:
                raise MemoryError('Encoded proxies exceed remaining RAM budget. Increase Proxy RAM budget; storage is written only after decoding finishes.')
            if self.abort.is_set():
                raise RuntimeError('Penulisan proxy berhenti.')
            self.job.check()
            self.used += size
            self.peak = max(self.peak,self.used)

    def release(self, size):
        with self.condition:
            self.used -= size
            self.condition.notify_all()

    def wake(self):
        with self.condition:
            self.condition.notify_all()


def _metadata(job, tools, path):
    # The same header fields and FPS formula as proxy_engine.get_video_info.
    import json
    payload=job.run([tools.ffprobe,'-v','error','-select_streams','v:0',
        '-show_entries','format=duration:stream=r_frame_rate,avg_frame_rate',
        '-of','json',str(path)],timeout=30)
    data=json.loads(payload)
    duration=float(data['format']['duration'])
    stream=data['streams'][0]
    raw=stream.get('r_frame_rate') or stream.get('avg_frame_rate') or '0/0'
    if '/' in raw:
        num,den=raw.split('/')
        fps=float(num)/float(den) if float(den) else 0.0
    else:
        fps=float(raw)
    if duration <= 0 or fps <= 0:
        raise RuntimeError('FFprobe did not provide valid duration or frame rate.')
    return duration,fps


def _publish_webp(data, dest):
    """Commit a complete WebP to its final folder without creating a temp folder."""
    temp=dest.with_name('.'+dest.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temp.open('wb') as handle:
            handle.write(data)
        os.replace(temp,dest)
    finally:
        temp.unlink(missing_ok=True)


def run(job, video, opts, tools, output, force=False):
    from core import check_source
    with stage_episode(job, video['path'], opts.ram_mib*1024*1024) as (source, source_size):
        check_source(video)
        return _run_staged(job, video, opts, tools, output, force, source, source_size)


def _run_staged(job, video, opts, tools, output, force, source, source_size):
    """Return (number of unique samples, number of new/replaced files)."""
    from core import Cancelled, connect, valid_webp, check_source
    duration,fps=_metadata(job,tools,source)
    total_frames=int(duration*fps)
    if total_frames < opts.interval:
        raise RuntimeError('Video is too short for the selected interval.')
    workers,segments=proxy_engine.compute_segments(total_frames,fps,duration,opts.interval,opts.threads)
    internal=max(1,(os.cpu_count() or workers)//workers)
    job.log(f'Proxy RAM: {workers}/{opts.threads} parallel FFmpeg processes; internal threads {internal}; '
            f'total RAM budget {opts.ram_mib} MiB; source {source_size/(1024*1024):.1f} MiB; deferred storage writes.')
    output.mkdir(parents=True,exist_ok=True)
    abort=threading.Event()
    buffer=RamBudget(opts.ram_mib*1024*1024-source_size,job,abort)
    pending=queue.SimpleQueue()
    sentinel=object()
    write_error=[]
    written=[0]
    produced=set()

    def writer():
        records=[]
        processed=0
        try:
            while True:
                item=pending.get()
                if item is sentinel:
                    break
                n,data=item
                try:
                    if abort.is_set() or job.cancel.is_set():
                        continue
                    if n in produced:
                        continue  # The attached script keeps the first filename on overlap.
                    produced.add(n)
                    dest=output/f'p{n//opts.interval:08}.webp'
                    if force or not (dest.exists() and valid_webp(dest)):
                        _publish_webp(data,dest)
                        written[0]+=1
                    records.append((video['id'],n,dest.relative_to(job.root).as_posix()))
                    processed+=1
                    if len(records)>=512:
                        with connect(job.root) as c:
                            c.executemany('INSERT INTO frames(video,n,proxy) VALUES(?,?,?) '
                                'ON CONFLICT(video,n) DO UPDATE SET proxy=excluded.proxy',records)
                        records.clear()
                        job.log(f'Proxies saved: {processed} images; peak RAM {buffer.peak/(1024*1024):.2f} MiB.')
                finally:
                    buffer.release(len(data))
            if records and not abort.is_set() and not job.cancel.is_set():
                with connect(job.root) as c:
                    c.executemany('INSERT INTO frames(video,n,proxy) VALUES(?,?,?) '
                        'ON CONFLICT(video,n) DO UPDATE SET proxy=excluded.proxy',records)
        except BaseException as exc:
            write_error.append(exc)
            abort.set()
            buffer.wake()
            # Drain enqueued data so blocked decoders can exit promptly.
            while True:
                item=pending.get()
                if item is sentinel:
                    return
                buffer.release(len(item[1]))

    writer_thread=threading.Thread(target=writer,name='proxy-hdd-writer',daemon=True)
    # Publication starts only once all segment decoders have completed.
    writer_started=False

    def segment(entry):
        seg,start_frame,seek,length=entry
        timeout=max(180,length*8+180)  # Same timeout as the attached script.
        cmd=proxy_engine.build_ffmpeg_command(source,'-',seek,length,opts.interval,
            opts.quality,'yuv444p',True,opts.divisor,False,internal)
        cmd[0]=tools.ffmpeg
        cmd[-2]='image2pipe'  # The only necessary change: write WebP into RAM.
        flags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0
        for attempt in range(1,proxy_engine.MAX_RETRIES_PER_SEGMENT+2):
            job.check()
            if abort.is_set():
                raise RuntimeError('Penulisan proxy berhenti.')
            count=0
            stderr_tail=deque(maxlen=128)
            job.log(f'Segment {seg+1}/{workers} mulai: -ss {seek:.3f}s -t {length:.3f}s; '
                    f'attempt {attempt}; FFmpeg → RAM.')
            p=subprocess.Popen([str(x) for x in cmd],stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=1024*1024,creationflags=flags)
            with job.lock:
                job.procs.add(p)
            stopped=threading.Event()
            def read_stderr():
                try:
                    while True:
                        piece=p.stderr.read(4096)
                        if not piece:
                            break
                        stderr_tail.extend(piece)
                except OSError:
                    pass
            def watchdog():
                began=time.monotonic()
                while p.poll() is None:
                    if job.cancel.wait(.1) or abort.is_set() or time.monotonic()-began>timeout:
                        stopped.set()
                        p.terminate()
                        try:p.wait(2)
                        except subprocess.TimeoutExpired:p.kill()
                        return
            stderr_thread=threading.Thread(target=read_stderr,daemon=True)
            guard=threading.Thread(target=watchdog,daemon=True)
            stderr_thread.start();guard.start()
            error=None
            try:
                while True:
                    job.check()
                    if abort.is_set():
                        raise RuntimeError('Penulisan proxy berhenti.')
                    head=p.stdout.read(12)
                    if not head:
                        break
                    if len(head)!=12 or head[:4]!=b'RIFF' or head[8:]!=b'WEBP':
                        raise RuntimeError('Invalid FFmpeg WebP stream.')
                    size=int.from_bytes(head[4:8],'little')+8
                    if size<20 or size>256*1024*1024:
                        raise RuntimeError(f'Invalid WebP image size: {size}.')
                    buffer.reserve(size)
                    try:
                        body=_read_exact(p.stdout,size-12)
                        pending.put((start_frame+count*opts.interval,head+body))
                    except BaseException:
                        buffer.release(size)
                        raise
                    count+=1
                p.wait()
                if p.returncode:
                    raise RuntimeError(f'FFmpeg exit {p.returncode}: '+bytes(stderr_tail).decode(errors='replace')[-500:])
            except BaseException as exc:
                error=exc
                if p.poll() is None:
                    p.terminate()
                    try:p.wait(2)
                    except subprocess.TimeoutExpired:p.kill()
            finally:
                p.stdout.close()
                stderr_thread.join(timeout=2)
                guard.join(timeout=2)
                p.stderr.close()
                with job.lock:
                    job.procs.discard(p)
            job.check()
            if abort.is_set():
                raise RuntimeError('Penulisan proxy berhenti.')
            if error is None:
                job.log(f'Segment {seg+1}/{workers} completed: {count} images streamed through RAM.')
                return count
            if isinstance(error, MemoryError):
                raise error
            if attempt<=proxy_engine.MAX_RETRIES_PER_SEGMENT:
                job.log(f'Segment {seg+1}/{workers} failed; retrying immediately: {error}')
            else:
                raise RuntimeError(f'Segment {seg+1}/{workers} failed after {attempt} attempts: {error}')

    errors=[]
    try:
        with ThreadPoolExecutor(max_workers=workers,thread_name_prefix='proxy-ram-segment') as pool:
            futures=[pool.submit(segment,entry) for entry in segments]
            for future in as_completed(futures):
                try:
                    future.result()
                except BaseException as exc:
                    if not errors:errors.append(exc)
                    abort.set()
                    buffer.wake()
        job.check()
        if errors:
            raise errors[0]
        check_source(video)
        job.log('Episode decoding finished. Writing buffered proxies to storage in batches of 512.')
        pending.put(sentinel)
        writer_thread.start()
        writer_started=True
        writer_thread.join()
        job.check()
        if write_error:
            raise write_error[0]
        if errors:
            raise errors[0]
        if not produced:
            raise RuntimeError('FFmpeg produced no proxy images.')
        check_source(video)
        job.log(f'Proxy RAM completed: {len(produced)} unique frames; {written[0]} new images; '
                f'RAM puncak {buffer.peak/(1024*1024):.2f} MiB.')
        return len(produced),written[0]
    finally:
        if writer_started and writer_thread.is_alive():
            abort.set()
            buffer.wake()
            pending.put(sentinel)
            writer_thread.join(timeout=5)
