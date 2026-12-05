# Running

This repository ships the Python code, Flask UI, the default ST-GCN checkpoint, the RTMPose ONNX checkpoint, and the local YOLOv8 nano weight. Large demo videos are intentionally not committed to Git.

## Start the web app

```powershell
# Use your existing Python environment and existing PyTorch install.
pip install -r requirements.txt
$env:OLLAMA_MODEL = "gemma4:e2b"
python web_app.py
```

Open `http://127.0.0.1:4000`.

## Install local Gemma 4 with Ollama

Install Ollama on Windows, then pull the default local model:

```powershell
ollama pull gemma4:e2b
ollama run gemma4:e2b "你好，做个自我介绍"
```

The web app reads the model name from `OLLAMA_MODEL`. The default tested local model is `gemma4:e2b`.

PyTorch is still installed separately because the right wheel depends on your CUDA/CPU environment. Reuse your existing PyTorch install before running inference.

For a fully offline machine with no Python packages installed, prepare an offline wheelhouse or a prebuilt environment as well. This repository now includes the model weights, but it does not vendor every Python dependency wheel.

## Optional demo video folder

The upload flow works without the bundled demo videos. To make the example video selector use local videos, point `POSE_VIDEO_DIR` at a folder containing `.mp4` files:

```powershell
$env:POSE_VIDEO_DIR = "E:\Program\PoseClassifier\配套视频"
python web_app.py
```

AI feedback uses local Ollama with `gemma4:e2b` by default. If Ollama is not running or the model is not pulled, classification can still run, but the generated coach feedback will return a Gemma error message.

## Safety pipeline configuration

The safety rules and the workstation zones live in `config/safety/default.json` (not `config/default.json`). It holds the 14 enabled rules, the `zones` block for the danger / work / two-hand polygons, and the camera and model settings.

Update `config/safety/default.json` and restart the web app to change rule thresholds, durations, cooldowns, or zone coordinates.

## Safety self-tests

These two scripts do not need the visual stack or a GPU:

```powershell
python tests/test_safety_scenarios.py   # synthetic-skeleton checks for the rule scenarios
python tests/test_safety_web.py         # page and JSON API checks, Flask only
```

Full pose and hardhat detection still needs the PyTorch install and the weights from `requirements.txt`.
