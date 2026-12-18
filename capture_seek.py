"""Reference capture recipe: one precise timestamp seek / one PNG per mpv process."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import math
import json
from fractions import Fraction
import os
import tempfile


def command(mpv, source, n, fps, depth, compression, directory):
    # Keep the reference script's order, timestamp precision and pixel formats.
    return [mpv, source, '--no-config', '--no-audio', '--sub-visibility=no',
            '--vo=image', '--vo-image-format=png',
            f'--vo-image-png-compression={compression}', '--hr-seek=yes',
            f'--start={n/fps:.6f}', '--frames=1', f'--vo-image-outdir={directory}',
            '--vf=format=' + ('rgb24' if depth == 8 else 'rgb48')]


def run(job, video, pending, opts, tools, title):
    from core import Cancelled, connect, episode_folder, output_names, png_header, safe_name
    info=json.loads(job.run([tools.ffprobe,'-v','error','-select_streams','v:0',
        '-show_entries','stream=avg_frame_rate,r_frame_rate','-of','json',video['path']],timeout=30))
    stream=info['streams'][0]
    fps=0.0
    for key in ('avg_frame_rate','r_frame_rate'):
        try:
            fps=float(Fraction(stream.get(key,'0/0')))
            if fps > 0: break
        except (ValueError,ZeroDivisionError):
            pass
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError('Invalid source FPS for frame / FPS capture.')
    destination = job.root / output_names(job.root)['captures'] / episode_folder(job.root,video,'captures')
    destination.mkdir(parents=True,exist_ok=True)
    workers = min(opts.threads,len(pending))
    job.log(f'Capture mpv reference seek: {len(pending)} targets, {workers} parallel processes; FPS={fps:.12g}')

    def extract(frame):
        n = frame['n']
        for attempt in range(2):
            job.check()
            try:
                with tempfile.TemporaryDirectory(dir=destination,prefix=f'.capture_{n}_') as td:
                    job.run(command(tools.mpv,video['path'],n,fps,opts.depth,opts.compression,td),timeout=120)
                    generated = Path(td)/'00000001.png'
                    if png_header(generated) != (video['width'],video['height'],opts.depth):
                        raise RuntimeError('PNG dimensions / bit depth mismatch.')
                    name = f'{safe_name(title)}_{safe_name(video["season"])}_E{safe_name(video["episode"])}_{video["id"]}_f{n:08}_{opts.depth}b_mpv.png'
                    dest = destination/name
                    job.check()
                    os.replace(generated,dest)
                    return n,dest.relative_to(job.root).as_posix()
            except Cancelled:
                raise
            except Exception as exc:
                if attempt:
                    raise RuntimeError(f'Frame {n} failed after 2 attempts: {exc}') from exc
                job.log(f'Retrying frame {n}: {exc}')
    saved=0
    errors=[]
    # Threads orchestrate independent mpv OS processes, matching Pool.imap_unordered.
    # Bound submission to one worker-sized batch so cancellation avoids a huge queue.
    with ThreadPoolExecutor(max_workers=workers,thread_name_prefix='capture-mpv-seek') as pool:
        remaining=iter(pending)
        active={pool.submit(extract,f):f['n'] for f in [next(remaining) for _ in range(workers)]}
        while active:
            future=next(as_completed(active))
            n=active.pop(future)
            try:
                n,path=future.result()
                with connect(job.root) as c:
                    c.execute('UPDATE frames SET png=?,depth=?,engine=? WHERE video=? AND n=?',
                              (path,opts.depth,'mpv-seek-v1',video['id'],n))
                saved+=1
                job.log(f'Saved PNG {saved}/{len(pending)}: frame {n}')
            except Cancelled:
                job.stop()
            except Exception as exc:
                errors.append(str(exc)); job.log(str(exc))
            if not job.cancel.is_set():
                f=next(remaining,None)
                if f is not None:
                    active[pool.submit(extract,f)]=f['n']
    job.check()
    if errors:
        raise RuntimeError(f'{len(errors)} capture frames failed; {saved} successful PNGs preserved.\n'+'\n'.join(errors))
    return saved
