# Video Slide Extractor

Turn a recording with on-screen slides into a deck without reviewing the video frame by frame. Video Slide Extractor finds slide changes and saves the selected frames as PowerPoint, PDF, or PNG.

## Run it

Install Python 3.10+ and put FFmpeg and FFprobe on your PATH. Run the following commands from this folder.

```sh
python -m pip install -r requirements.txt
python video_slide_extractor.py run recording.mp4 result
```

PowerPoint is the default. Add `--format pdf`, `--format png`, or `--format pptx pdf png` to choose formats. Each page or slide contains a picture of the original frame. The export includes a timestamp index, and the audit folder contains previews and the proposed selection. Use a new output directory for each run.

## How it works

The detector samples small frames every two seconds and measures how much of the picture changed beyond normal frame-to-frame variation. It favors changes that persist and merges likely duplicates and small cumulative builds. It extracts the selected frames at source resolution.

- Use `--region LEFT TOP RIGHT BOTTOM` in source pixels to exclude a side panel or shared-screen border. The same region is used for export.
- Use `--ignore-lower-corners` for small presenter insets. Use `--camera-at 25` for a representative camera-only shot. Repeat the flag for other shots.
- Use `--start 60 --end 1800` to limit the time range. Use `--step 1 --min-hold 2` for quicker changes, or `--keep-builds` to retain progressive steps.

Brief slides, subtle edits, and unrecognized camera shots can need review.

### Flag likely camera shots

Use `--review-faces` on a scan or run to review large central faces. The extractor checks five source frames over roughly one second and measures mouth movement relative to eye spacing. It looks for a continuous shot of a single, large central face. A small or off-center face alone, a second detected face, a still portrait, and an uncertain shot all keep their slide eligibility. The scan report and contact sheet show the results. Review mode leaves the selection intact.

Use `--exclude-live-camera` to opt in to dropping candidates with sustained face tracking and measured mouth movement. Review the audit before relying on the export. For example, a video embedded in a slide can contain a live speaker, and a quiet speaker may not move enough to be excluded. To restore a flagged candidate, add its ID back to the selection JSON and re-export.

The optional flag uses the same MediaPipe Face Mesh settings as Sniplet. In a separate environment, install `mediapipe==0.10.21`, `protobuf>=4.25.3,<5`, `numpy>=1.26,<2`, and `opencv-contrib-python>=4.8,<4.12` alongside the standard requirements. The ordinary scan needs only the standard requirements.

### Review pixel motion in static-slide recordings

Use `--review-pixel-motion` to measure image movement over five frames in a one-second window. The measurement uses only the central area, leaving out the screen edges and corners where presenter tiles normally sit. The scan records the lower median percentage of changed pixels, so at least three of the four adjacent comparisons must pass the threshold.

Use `--exclude-camera-by-pixels` for static-slide layouts like the GCAS recordings. It excludes candidates when at least 1% of the central area changes above the compression-noise tolerance. Animated slides, embedded videos and centrally placed presenter tiles can also pass that threshold. Use review mode to check unfamiliar layouts before opting in. Neither pixel option requires MediaPipe.

## Optional audit

If you already use a vision-capable agent, give it [the audit prompt](prompt_slide_audit.md), the source video, and the result folder. It can check contact sheets, batch-request extra timestamps, and export a corrected deck. For a manual audit, edit `audit/selection.json` and run the export command below.

```sh
python video_slide_extractor.py export recording.mp4 reviewed --report result/audit/scan.json --selection result/audit/selection.json
```
