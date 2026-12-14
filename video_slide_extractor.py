"""Extract timestamped slide images from a video."""
import argparse
from io import BytesIO
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw


def ffmpeg(*args):
    return ["ffmpeg", "-nostdin", "-v", "error", *map(str, args)]


def probe(video):
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "stream=width,height:format=duration",
                                   "-of", "json", str(video)])
    info = json.loads(raw)
    if not info.get("streams"):
        raise ValueError("The input has no video stream.")
    video_stream = info["streams"][0]
    duration = float(info["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The video needs a finite duration.")
    return video_stream["width"], video_stream["height"], duration


def crop_filter(region):
    left, top, right, bottom = region
    return f"crop={right-left}:{bottom-top}:{left}:{top}:exact=1"


def thumbnail_size(region):
    left, top, right, bottom = region
    width, height = right - left, bottom - top
    scale = min(1, 384 / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def still(video, seconds, region, size=None):
    filters = crop_filter(region)
    if size:
        filters += f",scale={size[0]}:{size[1]}"
    data = subprocess.check_output(ffmpeg("-ss", seconds, "-noautorotate", "-i", video,
                                          "-map", "0:v:0", "-vf", filters, "-frames:v", 1,
                                          "-threads", 1, "-c:v", "png", "-f", "image2pipe", "-"))
    with Image.open(BytesIO(data)) as frame:
        return frame.convert("RGB")


def samples(video, start, end, step, region, size):
    width, height = size
    filters = f"fps=1/{step}:round=up,{crop_filter(region)},scale={width}:{height}"
    command = ffmpeg("-ss", start, "-t", end - start, "-threads", 4, "-noautorotate", "-i", video,
                     "-map", "0:v:0", "-vf", filters, "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    frame_bytes = width * height * 3
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        while data := process.stdout.read(frame_bytes):
            if len(data) != frame_bytes:
                raise RuntimeError("FFmpeg returned a partial frame.")
            yield np.frombuffer(data, np.uint8).reshape(height, width, 3)
        if process.wait():
            raise RuntimeError("FFmpeg could not finish the scan.")


def change_map(previous, current, tolerance=20):
    return np.max(np.abs(previous - current), axis=-1) > tolerance


def compare(previous, current, tolerance=20):
    return 100 * float(change_map(previous, current, tolerance).mean())


def is_build(previous, current, changed):
    """Recognize small additions on a largely uniform light or dark background."""
    background = np.median(previous, axis=0)
    old_ink = np.max(np.abs(previous - background), axis=-1) > 27
    if old_ink.mean() > .52:
        return False
    new_ink = np.max(np.abs(current - background), axis=-1) > 27
    added = (~old_ink & new_ink & changed).sum()
    return added >= .8 * changed.sum()


def detect(args, region, end, size):
    mask = np.ones((size[1], size[0]), dtype=bool)
    if args.ignore_lower_corners:
        height, width = max(1, round(size[1] * .23)), max(1, round(size[0] * .22))
        mask[-height:, :width] = mask[-height:, -width:] = False
        if not mask.any():
            raise ValueError("The region is too small for the corner mask.")
    ref_pixels = [np.asarray(still(args.video, t, region, size))[mask][::4].astype(np.int16)
                  for t in args.camera_at]
    frames, camera, differences = [], [], []
    previous = None
    for frame in samples(args.video, args.start, end, args.step, region, size):
        pixels = frame[mask].astype(np.int16)
        camera.append(any(compare(pixels[::4], ref, 36) < 33 for ref in ref_pixels))
        differences.append(compare(previous, pixels) if previous is not None else 0)
        frames.append(frame)
        previous = pixels
    if not frames:
        raise ValueError("No frames were sampled. Try a smaller --step.")
    quiet = [d for i, d in enumerate(differences[1:], 1) if not (camera[i-1] or camera[i])]
    baseline = float(np.quantile(quiet, .40)) if quiet else 0
    threshold = max(.26, min(3.0, 3 * baseline))
    starts = [0] + [i for i in range(1, len(frames))
                    if camera[i] != camera[i-1] or (not camera[i] and differences[i] >= threshold)]
    candidates, keep = [], []
    previous_slide = None
    for first, stop in zip(starts, starts[1:] + [len(frames)]):
        if camera[first]:
            continue
        length = stop - first
        # The last sample preserves late additions below the cut threshold.
        pick = stop - 1
        pixels = frames[pick][mask].astype(np.int16)
        number = len(candidates) + 1
        end_time = min(end, args.start + stop * args.step)
        start_time = args.start + first * args.step
        reason = "slide"
        if end_time - start_time < args.min_hold:
            reason = "short hold"
        elif previous_slide is not None:
            changed = change_map(previous_slide, pixels)
            magnitude = 100 * float(changed.mean())
            if magnitude < threshold:
                reason = "near duplicate"
            elif not args.keep_builds and magnitude <= 6 and is_build(previous_slide, pixels, changed):
                reason = "cumulative build"
                keep.pop()
        if reason in ("slide", "cumulative build"):
            keep.append(number)
            previous_slide = pixels
        candidates.append({"id": number, "start_seconds": round(start_time, 3),
                           "end_seconds": round(end_time, 3),
                           "seconds": round(args.start + pick * args.step, 3),
                           "reason": reason, "review": reason != "slide" or first == 0
                           or camera[first-1] or differences[first] < 2 * threshold,
                           "before_sample": max(0, first - 1), "sample": pick})
    return frames, candidates, keep, threshold


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def sheets(pictures, directory, prefix, columns):
    batch_size = columns * 4
    for offset in range(0, len(pictures), batch_size):
        batch = pictures[offset:offset+batch_size]
        tile_w, tile_h, header = 320, 192, 24
        sheet = Image.new("RGB", (columns * tile_w, math.ceil(len(batch)/columns) * (tile_h+header)), "#222222")
        labels = ImageDraw.Draw(sheet)
        for i, (frame, label) in enumerate(batch):
            x, y = (i % columns) * tile_w, (i // columns) * (tile_h + header)
            image = frame.copy()
            image.thumbnail((tile_w, tile_h))
            sheet.paste(image, (x + (tile_w-image.width)//2, y + header))
            labels.text((x+5, y+5), label, fill="white")
        sheet.save(directory / f"{prefix}-{offset//batch_size+1:02}.jpg", quality=83)


def face_detector():
    """Create the same static Face Mesh detector used by Sniplet."""
    try:
        from mediapipe import solutions
        return solutions.face_mesh.FaceMesh(static_image_mode=True, max_num_faces=2,
                                            refine_landmarks=True, min_detection_confidence=.6)
    except (ImportError, AttributeError) as error:
        raise RuntimeError("Face review requires MediaPipe 0.10.21 and protobuf 4.x.") from error


def face_landmarks(frame, detector):
    faces = detector.process(frame).multi_face_landmarks or []
    return [np.array([(point.x, point.y) for point in face.landmark]) for face in faces]


def central_face(points):
    width, height = np.ptp(points, axis=0)
    x, y = points.mean(axis=0)
    return .25 <= x <= .75 and .20 <= y <= .80 and width >= .12 and height >= .15


def face_position(frame, detector):
    """Flag large central faces. Portraits on slides can also match."""
    faces = face_landmarks(frame, detector)
    if any(central_face(points) for points in faces):
        return "large central face"
    return "small or off-center face" if faces else "no detected face"


def camera_motion(frames, detector):
    """Look for articulation in a continuous shot of a single central face."""
    if len(frames) < 5:
        return "too few frames"
    width = frames[0].shape[1]
    height = frames[0].shape[0]
    centers, openings = [], []
    previous = None
    for frame in frames:
        pixels = frame.astype(np.int16)
        if previous is not None and compare(previous, pixels, tolerance=32) > 24:
            return "shot changes"
        previous = pixels
        faces = face_landmarks(frame, detector)
        if len(faces) > 1:
            return "multiple faces, keep"
        if not faces or not central_face(faces[0]):
            return "no continuous central face"
        points = faces[0] * [width, height]
        eye_distance = np.linalg.norm(points[33] - points[263])
        if eye_distance < 1:
            return "unreliable landmarks"
        centers.append(faces[0][1])
        openings.append(np.linalg.norm(points[13] - points[14]) / eye_distance)
    if np.max(np.ptp(centers, axis=0)) > .10:
        return "face position changes"
    return "central face articulates" if np.ptp(openings) >= .075 else "central face mostly still"


def motion_frames(video, seconds, start, region):
    """Read five frames ending near the candidate, within its detected hold."""
    if seconds - start < 1:
        return []
    size = thumbnail_size(region)
    width, height = size
    filters = f"{crop_filter(region)},scale={width}:{height},fps=5"
    data = subprocess.check_output(ffmpeg("-ss", seconds - 1, "-threads", 2, "-noautorotate",
                                          "-i", video, "-map", "0:v:0", "-vf", filters,
                                          "-frames:v", 5, "-pix_fmt", "rgb24", "-threads", 1,
                                          "-f", "rawvideo", "-"))
    return np.frombuffer(data, np.uint8).reshape(-1, height, width, 3)


def center_motion_percent(frames):
    """Measure sustained changes in the image interior, away from presenter tiles."""
    if len(frames) < 5:
        return None
    height, width = frames[0].shape[:2]
    center = frames[:, round(.18 * height):round(.83 * height),
                    round(.20 * width):round(.80 * width)].astype(np.int16)
    if not center.size:
        return None
    changes = np.max(np.abs(np.diff(center, axis=0)), axis=-1) > 8
    fractions = sorted(changes.mean(axis=(1, 2)))
    # Use the lower median so a one-frame flash cannot supply enough pairs.
    return 100 * float(fractions[(len(fractions) - 1) // 2])


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def scan(args, info, folder):
    width, height, duration = info
    region = args.region or (0, 0, width, height)
    left, top, right, bottom = region
    end = args.end if args.end is not None else duration
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise ValueError("The region must be contained in the source frame.")
    if not (0 <= args.start < end <= duration and 0 < args.step <= end-args.start
            and args.min_hold >= 0 and math.isfinite(args.min_hold)
            and all(0 <= t < duration for t in args.camera_at)):
        raise ValueError("Check the analysis range, sample interval, minimum hold, and camera timestamps.")
    size = thumbnail_size(region)
    frames, candidates, keep, threshold = detect(args, region, end, size)
    if args.review_pixel_motion or args.exclude_camera_by_pixels:
        selected_ids = set(keep)
        excluded = set()
        for candidate in candidates:
            if candidate["id"] not in selected_ids:
                continue
            try:
                nearby = motion_frames(args.video, candidate["seconds"],
                                       candidate["start_seconds"], (0, 0, width, height))
                percent = center_motion_percent(nearby)
            except (subprocess.CalledProcessError, ValueError):
                percent = None
            candidate["center_motion_percent"] = percent
            if args.exclude_camera_by_pixels and percent is not None and percent >= 1:
                candidate["excluded_by_pixel_motion"] = True
                excluded.add(candidate["id"])
        keep = [identifier for identifier in keep if identifier not in excluded]
    if args.review_faces or args.exclude_live_camera:
        selected_ids = set(keep)
        excluded = set()
        full_frame = (0, 0, width, height)
        with face_detector() as detector:
            for candidate in candidates:
                if candidate["id"] in selected_ids:
                    candidate["face_position"] = face_position(frames[candidate["sample"]], detector)
                    if candidate["face_position"] == "large central face":
                        try:
                            nearby = motion_frames(args.video, candidate["seconds"],
                                                   candidate["start_seconds"], full_frame)
                            result = camera_motion(nearby, detector)
                        except (subprocess.CalledProcessError, ValueError):
                            result = "frame read failed"
                        candidate["face_motion"] = result
                        if args.exclude_live_camera and result == "central face articulates":
                            candidate["excluded_as_live_camera"] = True
                            excluded.add(candidate["id"])
        keep = [identifier for identifier in keep if identifier not in excluded]
    folder.mkdir()
    manifest = {"source": args.video.name, "source_bytes": args.video.stat().st_size,
                "duration": duration, "region": region, "sample_seconds": args.step,
                "range_seconds": [args.start, end], "samples": len(frames),
                "threshold_percent": round(threshold, 3), "candidates": candidates, "keep": keep}
    write_json(folder / "scan.json", manifest)
    write_json(folder / "selection.json", {"keep": keep, "add_seconds": []})
    previews, edges = [], []
    kept = set(keep)
    for row in candidates:
        identifier = row["id"]
        label = f'{identifier} | {row["seconds"]:g}s' + (" | selected" if identifier in kept else "")
        if row.get("excluded_as_live_camera") or row.get("excluded_by_pixel_motion"):
            label += " | camera excluded"
        elif (row.get("center_motion_percent") or 0) >= 1:
            label += " | moving center"
        elif row.get("face_motion") == "central face articulates":
            label += " | live face"
        elif row.get("face_position") == "large central face":
            label += " | check face"
        preview = Image.fromarray(frames[row["sample"]])
        previews.append((preview, label))
        if row["review"]:
            edges.extend([(Image.fromarray(frames[row["before_sample"]]), f"{identifier} | before"),
                          (preview, f'{identifier} | {row["reason"]}')])
    sheets(previews, folder, "candidates", 3)
    sheets(edges, folder, "review", 2)
    print(f"Scanned {len(frames)} samples. Selected {len(keep)} of {len(candidates)} candidates.")
    return manifest


def export(args, manifest, folder):
    if (args.video.name, args.video.stat().st_size) != (manifest["source"], manifest["source_bytes"]):
        raise ValueError("The report belongs to a different source video.")
    selection = read_json(args.selection) if args.selection else {"keep": manifest["keep"]}
    by_id = {c["id"]: c["seconds"] for c in manifest["candidates"]}
    times = [by_id[i] for i in selection["keep"]] + selection.get("add_seconds", [])
    if not times:
        print("No slides selected. Review the scan before exporting.")
        return
    if len(set(times)) != len(times) or not all(0 <= t < manifest["duration"] for t in times):
        raise ValueError("Selection timestamps must be unique and inside the video.")

    from pptx import Presentation
    from pptx.util import Inches

    folder.mkdir()
    region = manifest["region"]
    images = []
    entries = []
    for i, seconds in enumerate(sorted(times), 1):
        frame = still(args.video, seconds, region)
        images.append(frame)
        entry = {"slide": i, "seconds": seconds}
        if "png" in args.format:
            name = f"slide-{i:03}.png"
            frame.save(folder / name, compress_level=1)
            entry["file"] = name
        entries.append(entry)

    if "pptx" in args.format:
        width, height = images[0].size
        deck = Presentation()
        scale = 10 / max(width, height)
        deck.slide_width, deck.slide_height = Inches(width * scale), Inches(height * scale)
        for frame in images:
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            png = BytesIO()
            frame.save(png, format="PNG", compress_level=1)
            png.seek(0)
            slide.shapes.add_picture(png, 0, 0, width=deck.slide_width, height=deck.slide_height)
        deck.save(folder / "slides.pptx")
    if "pdf" in args.format:
        images[0].save(folder / "slides.pdf", save_all=True, append_images=images[1:], resolution=120)
    write_json(folder / "index.json", entries)
    print(f"Exported {len(images)} slides to {folder}.")


def inspect(args, info):
    width, height, duration = info
    if not all(0 <= t < duration for t in args.at):
        raise ValueError("Inspection timestamps must be inside the video.")
    region = (0, 0, width, height)
    size = thumbnail_size(region)
    pictures = [(still(args.video, seconds, region, size), f"{seconds:g}s") for seconds in args.at]
    args.output.mkdir()
    sheets(pictures, args.output, "inspect", 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "scan", "inspect", "export"):
        command = commands.add_parser(name)
        command.add_argument("video", type=Path)
        command.add_argument("output", type=Path, help="a new output directory")
        if name in ("run", "scan"):
            command.add_argument("--step", type=float, default=2)
            command.add_argument("--min-hold", type=float, default=4)
            command.add_argument("--start", type=float, default=0)
            command.add_argument("--end", type=float)
            command.add_argument("--camera-at", action="append", type=float, default=[])
            command.add_argument("--region", nargs=4, type=int, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
            command.add_argument("--ignore-lower-corners", action="store_true")
            command.add_argument("--keep-builds", action="store_true")
            command.add_argument("--review-faces", action="store_true",
                                 help="review face position and motion without changing the slide selection")
            command.add_argument("--exclude-live-camera", action="store_true",
                                 help="exclude shots with one articulating central face; review the audit")
            command.add_argument("--review-pixel-motion", action="store_true",
                                 help="measure movement away from the screen edges without changing selection")
            command.add_argument("--exclude-camera-by-pixels", action="store_true",
                                 help="exclude sustained motion in the screen center; calibrated on lecture recordings")
        if name in ("run", "export"):
            command.add_argument("--format", nargs="+", choices=("pptx", "pdf", "png"), default=["pptx"])
        if name == "export":
            command.add_argument("--report", type=Path, required=True)
            command.add_argument("--selection", type=Path)
        if name == "inspect":
            command.add_argument("--at", nargs="+", type=float, required=True)

    args = parser.parse_args()
    if not args.video.is_file() or args.output.exists() or not args.output.parent.is_dir():
        parser.error("Provide an existing video and a new output directory inside an existing folder.")
    try:
        if args.command == "export":
            export(args, read_json(args.report), args.output)
        elif args.command == "inspect":
            inspect(args, probe(args.video))
        else:
            info = probe(args.video)
            if args.command == "run":
                args.output.mkdir()
                args.selection = None
                manifest = scan(args, info, args.output / "audit")
                export(args, manifest, args.output / "export")
            else:
                scan(args, info, args.output)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
