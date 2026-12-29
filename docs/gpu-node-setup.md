# TinyBox GPU Node Setup (Debian 12 + GTX 1660 Ti)

This guide configures a Debian 12 TinyBox Framework node to run **5-minute exclusive GPU leases** with ~1-2 second container boot times.

## 1. Install NVIDIA Driver & Container Toolkit

```bash
sudo apt-get update
sudo apt-get install -y nvidia-driver firmware-misc-nonfree curl gnupg

curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | \
  sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

## 2. Enable GPU Persistence Mode

Keeping the NVIDIA driver initialized eliminates the 2-3 second cold-start penalty on every 5-minute lease:

```bash
sudo nvidia-smi -pm 1
sudo systemctl enable --now nvidia-persistenced || true
```

## 3. Pre-Warm the Allowed GPU Images

Pre-pull and pre-build both allowed images so user jobs boot immediately:

```bash
docker pull nvidia/cuda:12.4.1-runtime-ubuntu22.04
docker build -t tinybox-gpu-py312:latest -f docker/Dockerfile.gpu-py312 .
```

Verify CUDA inside Docker:

```bash
docker run --rm --gpus all tinybox-gpu-py312:latest \
  python3 -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

## 4. Enable GPU Leases in TinyBox Framework `.env`

Add these lines to your node's `.env` and restart `tinybox-framework`:

```env
TINYBOX_GPU_ENABLED=true
TINYBOX_GPU_MODEL=GTX 1660 Ti
TINYBOX_GPU_VRAM_MB=6144
TINYBOX_GPU_MAX_DURATION_SEC=300
TINYBOX_GPU_OUTPUT_MAX_MB=256
TINYBOX_GPU_OUTPUT_RETENTION_SEC=1800
```

```bash
sudo systemctl restart tinybox-framework
curl http://127.0.0.1:8000/health
```

Finally, register the node in `https://tinybox.aayushsrivastava.com/admin` under **Nodes** with **Enable 5-Minute Exclusive GPU Leases** checked.
