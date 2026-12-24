# Hover Lime · Local voice assistant for RIG Hover

[Hover Lime (青柠)](../README.md) lets you talk to a RIG Hover robot in Mandarin, request music and ask questions about camera images. The ESP32-S3 handles wake-up, audio capture and playback. An Apple Silicon Mac on the same network runs SenseVoice for speech recognition, Qwen3.5-9B via MLX for conversation and vision, and Qwen3-TTS for speech synthesis.

## Try the music demo without a robot

On a Mac with Homebrew, run the commands below to render “Jingle Bells” from a score and check the Opus audio stream. This demo needs no account or model weights. Only the `afplay` command plays audio through your speakers.

```sh
brew install uv opus ffmpeg
git clone https://github.com/DeanThompson/hover-lime.git
cd hover-lime
./lime setup
./lime demo
afplay .local/songs/1.wav
./lime test
```

## Rehearse a voice request on Apple Silicon

For local inference, run `./lime setup mac`, `./lime models`, `./lime verify`, then `./lime rehearsal`. The rehearsal uses synthetic speech and an in-memory receiver. Allow at least 15 GB of free disk space for setup and models.

## Connect a robot

The supported baseline is the CN RIG Hover 3.8.9, ESP32-S3, 16 MiB. Read the [hardware guide](../firmware/README.md) before attaching a board. Setup never flashes a device. Avoid using first-install instructions on an already modified robot. An existing pairing must be retired before a new owner uses the robot.

Keep voice and snapshots on a trusted private network. The optional preview uses a unique local pairing key. Never share the build folder, backup or runtime data. [Privacy](../SECURITY.md) · [Agent integration](syfo.md) · [Contributing](../CONTRIBUTING.md)
