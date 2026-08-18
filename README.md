# DTI DVSS `.dvs` extractor

Extracts the H.264 camera streams from `.dvs` files created by DTI Group's DVSS software.

One-shot vibe coded to solve an immediate one-off need. Maybe it will be helpful to someone else.

Requires Python 3.10 or newer, ffmpeg optional. The script otherwise uses only the Python standard library.

## Extract raw H.264 files

```sh
python3 dvs_extract.py recording.dvs --output-dir output
```

This creates one `.h264` file for each camera in the recording.

## Create MP4 files

Install [FFmpeg](https://ffmpeg.org/) first. On macOS with Homebrew:

```sh
brew install ffmpeg
```

Then run:

```sh
python3 dvs_extract.py recording.dvs --output-dir output --mp4
```

This creates one `.mp4` file for each camera. The video is copied without re-encoding.

To extract only one camera, add its exact name:

```sh
python3 dvs_extract.py recording.dvs --output-dir output --mp4 --camera ForwardFacing-B
```

The original `.dvs` file is not modified.
