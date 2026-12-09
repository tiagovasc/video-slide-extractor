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

## Optional audit

If you already use a vision-capable agent, give it [the audit prompt](prompt_slide_audit.md), the source video, and the result folder. It can check contact sheets, batch-request extra timestamps, and export a corrected deck. For a manual audit, edit `audit/selection.json` and run the export command below.

```sh
python video_slide_extractor.py export recording.mp4 reviewed --report result/audit/scan.json --selection result/audit/selection.json
```
