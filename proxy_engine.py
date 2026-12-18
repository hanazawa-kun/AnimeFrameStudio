import os
import json
import time
import shutil
import threading
import subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed






FOLDER_INPUT = r'E:/Anime/[Nekomoe kissaten&VCB-Studio] Tokidoki Bosotto Russia-go de Dereru Tonari no Alya-san [Ma10p_1080p]/-'
FOLDER_OUT   = r'E:/Dataset/Bahan_Dataset/AlyaS1-BD'
EXTENSIONS   = ('.mkv', '.mp4')


INTERVAL      = 1     
QUALITY       = 70
RESIZE        = True
RESIZE_FACTOR = 4





USE_CUDA = False





MAX_CUDA_SESSIONS = 3





MAX_THREADS = 16






FFMPEG_INTERNAL_THREADS = None









SEGMENT_MODE = 'auto'          
MANUAL_SEGMENT_COUNT = 32      


MAX_RETRIES_PER_SEGMENT = 2    
RETRY_DELAY_SECONDS = 1.5      



PRINT_LOCK = threading.Lock()


def log(msg):
    """Thread-safe output to prevent interleaved log lines."""
    with PRINT_LOCK:
        print(msg)


def validate_config():
    """Validate settings before processing any video so configuration errors fail early."""
    errors = []

    if not isinstance(MAX_THREADS, int) or MAX_THREADS < 1:
        errors.append("MAX_THREADS must be an integer >= 1.")
    if not isinstance(MAX_CUDA_SESSIONS, int) or MAX_CUDA_SESSIONS < 1:
        errors.append("MAX_CUDA_SESSIONS must be an integer >= 1.")
    if USE_CUDA and MAX_CUDA_SESSIONS > MAX_THREADS:
        log(f"    [INFO] MAX_CUDA_SESSIONS ({MAX_CUDA_SESSIONS}) > MAX_THREADS ({MAX_THREADS}); "
            f"effective concurrency remains limited by MAX_THREADS.")
    if not isinstance(INTERVAL, int) or INTERVAL < 1:
        errors.append("INTERVAL must be an integer >= 1.")
    if not (0 <= QUALITY <= 100):
        errors.append("QUALITY must be between 0 and 100.")
    if RESIZE and (not isinstance(RESIZE_FACTOR, (int, float)) or RESIZE_FACTOR <= 0):
        errors.append("RESIZE_FACTOR must be > 0 when RESIZE=True.")
    if SEGMENT_MODE not in ('auto', 'manual'):
        errors.append("SEGMENT_MODE must be 'auto' or 'manual'.")
    if SEGMENT_MODE == 'manual':
        if not isinstance(MANUAL_SEGMENT_COUNT, int) or MANUAL_SEGMENT_COUNT < 1:
            errors.append("MANUAL_SEGMENT_COUNT must be an integer >= 1.")
    if FFMPEG_INTERNAL_THREADS is not None and (
            not isinstance(FFMPEG_INTERNAL_THREADS, int) or FFMPEG_INTERNAL_THREADS < 1):
        errors.append("FFMPEG_INTERNAL_THREADS must be None or an integer >= 1.")

    if errors:
        log("!!! INVALID CONFIGURATION:")
        for e in errors:
            log(f"    - {e}")
        return False
    return True


def check_tool_available(name):
    return shutil.which(name) is not None


def check_cuda_hwaccel_available():
    """Check FFmpeg CUDA support and explicitly fall back to CPU if unavailable."""
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-hwaccels'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15
        )
        return 'cuda' in result.stdout.lower()
    except Exception:
        return False


def get_video_info(input_file):
    """Read video duration and frame rate from FFprobe JSON."""
    cmd = [
        'ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'format=duration:stream=r_frame_rate,avg_frame_rate',
        '-of', 'json', str(input_file)
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, timeout=30)
        data = json.loads(result.stdout)
        duration = float(data['format']['duration'])
        stream = data['streams'][0]
        fps_raw = stream.get('r_frame_rate') or stream.get('avg_frame_rate') or '0/0'

        if '/' in fps_raw:
            num, den = fps_raw.split('/')
            den = float(den)
            fps = (float(num) / den) if den != 0 else 0.0
        else:
            fps = float(fps_raw)

        return duration, fps
    except Exception as e:
        log(f"   [ERROR] Could not read video information ({Path(input_file).name}): {e}")
        return 0.0, 0.0


def compute_segments(total_frames, fps, total_duration, interval, requested_segments):
    """Divide a video into interval-aligned segments without gaps or overlapping frame numbers.

    Return (effective_segment_count, segments)."""
    max_possible = max(1, total_frames // interval)
    effective_segments = max(1, min(requested_segments, max_possible))

    if effective_segments != requested_segments:
        log(f"    [INFO] Requested segment count ({requested_segments}) adjusted to "
            f"{effective_segments} (limited by video length and sample interval).")

    frames_per_segment = total_frames // effective_segments
    frames_per_segment = (frames_per_segment // interval) * interval
    if frames_per_segment == 0:
        frames_per_segment = interval

    segments = []
    for i in range(effective_segments):
        start_frame_offset = i * frames_per_segment
        start_time = start_frame_offset / fps
        if i == effective_segments - 1:
            
            segment_duration = total_duration - start_time + 1.0
        else:
            segment_duration = frames_per_segment / fps
        segments.append((i, start_frame_offset, start_time, segment_duration))

    return effective_segments, segments


def build_ffmpeg_command(input_file, temp_pattern, start_time, duration, interval,
                          quality, pix_fmt, resize, resize_factor, use_cuda, ffmpeg_threads):
    vf_filters = f"select='not(mod(n\\,{interval}))'"
    if resize:
        vf_filters += f",scale=iw/{resize_factor}:ih/{resize_factor}"
    vf_filters += f",format={pix_fmt}"

    command = ['ffmpeg']
    if use_cuda:
        command += ['-hwaccel', 'cuda']
    command += [
        '-threads', str(ffmpeg_threads),   
        '-ss', f"{start_time:.6f}",
        '-t', f"{duration:.6f}",
        '-i', str(input_file),
        '-sn', '-map_metadata', '-1',
        '-vf', vf_filters,
        
        
        
        '-fps_mode', 'passthrough',
        '-threads', str(ffmpeg_threads),   
        '-c:v', 'libwebp',
        '-lossless', '0',
        '-compression_level', '4',
        '-q:v', str(quality),
        '-f', 'image2',
        temp_pattern
    ]
    return command


def extract_segment(input_file, output_dir, start_time, duration, segment_id, interval,
                     quality, pix_fmt, fps, start_frame_offset, resize, resize_factor,
                     gpu_semaphore, cuda_enabled, ffmpeg_threads):
    """Process one segment using source-based frame numbers with explicit CPU fallback."""
    output_dir = Path(output_dir)
    temp_pattern = f"{output_dir}/temp_seg{segment_id:03d}_%06d.webp"
    timeout_s = max(180, duration * 8 + 180)

    
    attempts = []
    if cuda_enabled:
        attempts += ['cuda'] * (1 + MAX_RETRIES_PER_SEGMENT)
        attempts += ['cpu']  
    else:
        attempts += ['cpu'] * (1 + MAX_RETRIES_PER_SEGMENT)

    last_error = None
    success = False

    for attempt_no, mode in enumerate(attempts, 1):
        use_cuda = (mode == 'cuda')
        command = build_ffmpeg_command(input_file, temp_pattern, start_time, duration,
                                        interval, quality, pix_fmt, resize, resize_factor,
                                        use_cuda, ffmpeg_threads)
        acquired = False
        try:
            if use_cuda:
                gpu_semaphore.acquire()
                acquired = True

            subprocess.run(command, check=True, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=timeout_s)
            success = True
            break

        except subprocess.CalledProcessError as e:
            stderr_tail = (e.stderr or b'').decode(errors='ignore').strip()[-300:]
            last_error = f"exit={e.returncode} mode={mode} :: {stderr_tail}"
            log(f"   [WARNING] Segment {segment_id} attempt {attempt_no}/{len(attempts)} "
                f"({mode}) failed (exit {e.returncode}). Retrying...")
        except subprocess.TimeoutExpired:
            last_error = f"timeout mode={mode}"
            log(f"   [WARNING] Segment {segment_id} attempt {attempt_no}/{len(attempts)} "
                f"({mode}) timed out after {timeout_s:.0f} seconds. Retrying...")
        except Exception as e:
            last_error = f"system error mode={mode} :: {e}"
            log(f"   [WARNING] Segment {segment_id} attempt {attempt_no}/{len(attempts)} "
                f"({mode}) encountered a system error: {e}. Retrying...")
        finally:
            if acquired:
                gpu_semaphore.release()

        if attempt_no < len(attempts):
            time.sleep(RETRY_DELAY_SECONDS)

    if not success:
        for leftover in output_dir.glob(f"temp_seg{segment_id:03d}_*.webp"):
            try:
                leftover.unlink()
            except Exception:
                pass
        return (f"   [ERROR] Segment {segment_id} failed after {len(attempts)} attempts. "
                f"No frames in this segment were processed. Check the source video. "
                f"Last error: {last_error}")

    temp_files = sorted(output_dir.glob(f"temp_seg{segment_id:03d}_*.webp"))
    renamed_count = 0
    skipped_dupe = 0
    for i, temp_file in enumerate(temp_files):
        actual_frame = start_frame_offset + (i * interval)
        new_name = f"{actual_frame:06d}.webp"
        dest = output_dir / new_name
        try:
            if dest.exists():
                
                
                
                temp_file.unlink()
                skipped_dupe += 1
            else:
                temp_file.replace(dest)
                renamed_count += 1
        except Exception as e:
            log(f"   [WARNING] Segment {segment_id}: Could not process frame {actual_frame} -> {e}")

    note = f" ({skipped_dupe} duplicate frames skipped at segment boundaries)" if skipped_dupe else ""
    return f"   [OK] Segment {segment_id} complete. ({renamed_count} frames processed{note})"


def process_video_parallel(input_path, output_base, cuda_enabled):
    input_file = Path(input_path)
    output_dir = Path(output_base) / input_file.stem
    output_dir.mkdir(parents=True, exist_ok=True)

    log(f"\n>>> PROCESSING: {input_file.name}")
    total_duration, fps = get_video_info(input_file)

    if total_duration <= 0 or fps <= 0:
        log(f"!!! Could not read video information for {input_file.name}, video skipped.")
        return

    total_frames = int(total_duration * fps)
    if total_frames < INTERVAL:
        log(f"!!! Skipping video: {total_frames} frames is too short for sample interval {INTERVAL}.")
        return

    
    if SEGMENT_MODE == 'manual':
        requested_segments = MANUAL_SEGMENT_COUNT
    else:  
        requested_segments = MAX_THREADS

    num_segments, segment_plan = compute_segments(
        total_frames, fps, total_duration, INTERVAL, requested_segments
    )

    
    
    
    concurrency = max(1, min(MAX_THREADS, num_segments))

    ffmpeg_threads = FFMPEG_INTERNAL_THREADS or max(1, (os.cpu_count() or concurrency) // concurrency)

    pix_fmt = 'yuv444p'
    mode_desc = f"CUDA ON (max {MAX_CUDA_SESSIONS} concurrent sessions)" if cuda_enabled else "CPU ONLY"
    log(f"    Duration: {total_duration:.2f}s | FPS: {fps:.3f} | Segments: {num_segments} "
        f"({SEGMENT_MODE}) | Parallel threads: {concurrency}/{MAX_THREADS} | "
        f"Threads per FFmpeg process: {ffmpeg_threads} | Resize: {RESIZE} | {mode_desc}")

    
    gpu_semaphore = threading.Semaphore(MAX_CUDA_SESSIONS)

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = {}
        for (seg_id, start_frame_offset, start_time, segment_duration) in segment_plan:
            fut = executor.submit(
                extract_segment, input_file, output_dir,
                start_time, segment_duration, seg_id,
                INTERVAL, QUALITY, pix_fmt, fps, start_frame_offset, RESIZE, RESIZE_FACTOR,
                gpu_semaphore, cuda_enabled, ffmpeg_threads
            )
            futures[fut] = seg_id

        results = {}
        for fut in as_completed(futures):
            seg_id = futures[fut]
            try:
                results[seg_id] = fut.result()
            except Exception as e:
                results[seg_id] = f"   [ERROR] Unexpected error in segment {seg_id}: {e}"

        for seg_id in sorted(results.keys()):
            log(results[seg_id])


def main():
    if not validate_config():
        log("!!! Correct the configuration above before running this script.")
        return

    if not check_tool_available('ffmpeg') or not check_tool_available('ffprobe'):
        log("!!! FFmpeg / FFprobe not found in PATH. Install FFmpeg and verify it "
            "can run from the terminal (check with 'ffmpeg -version').")
        return

    cuda_enabled = False
    if USE_CUDA:
        if check_cuda_hwaccel_available():
            cuda_enabled = True
        else:
            log("!!! WARNING: USE_CUDA=True but this FFmpeg build does not report support for "
                "-hwaccel cuda (or no NVIDIA driver was detected). Using CPU automatically.")

    path_in = Path(FOLDER_INPUT)
    if not path_in.exists():
        log(f"Input folder not found: {FOLDER_INPUT}")
        return

    video_files = sorted([f for f in path_in.iterdir() if f.suffix.lower() in EXTENSIONS])

    if not video_files:
        log("No video files found.")
        return

    for index, video in enumerate(video_files, 1):
        log(f"\n{'='*60}")
        log(f"QUEUE [{index}/{len(video_files)}]")
        try:
            process_video_parallel(video, FOLDER_OUT, cuda_enabled)
        except Exception as e:
            
            log(f"!!! FATAL ERROR processing {video.name}: {e}. Continuing with the next video...")

    log(f"\n{'='*60}")
    log("--- FINISHED ---")


if __name__ == "__main__":
    main()
