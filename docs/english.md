# Hover Lime quick start

Run these commands in the repository root on an Apple Silicon Mac. The music demo works without a robot, an account or any model weights.

```sh
brew install uv opus ffmpeg
./lime setup
./lime demo
afplay .local/songs/1.wav
./lime test
```

For local inference, run `./lime setup mac`, `./lime models`, `./lime verify`, then `./lime rehearsal`. The rehearsal uses synthetic speech and an in-memory receiver. The full model download needs several GB of disk space.

The supported baseline is the CN RIG Hover 3.8.9, ESP32-S3, 16 MiB. Read the [hardware guide](../firmware/README.md) before attaching a board. Setup never flashes a device. Avoid using first-install instructions on an already modified robot. An existing pairing must be retired before a new owner uses the robot.

Keep voice and snapshots on a trusted private network. The optional preview uses a unique local pairing key. Never share the build folder, backup or runtime data. [Privacy](../SECURITY.md) · [Agent integration](syfo.md) · [Contributing](../CONTRIBUTING.md)
