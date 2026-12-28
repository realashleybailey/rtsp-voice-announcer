#!/usr/bin/env bash
set -euo pipefail

apt-get update
apt-get install -y curl ca-certificates ffmpeg python3 python3-venv espeak-ng tar

mkdir -p /opt/announce /etc/mediamtx

# Install MediaMTX
MEDIAMTX_VER="v1.12.2"
curl -fsSL "https://github.com/bluenviron/mediamtx/releases/download/${MEDIAMTX_VER}/mediamtx_${MEDIAMTX_VER}_linux_amd64.tar.gz" \
  | tar -xz -C /usr/local/bin mediamtx
cat << 'EOF' > /etc/mediamtx/mediamtx.yml
rtspAddress: :554
paths:
  all_others:
EOF

# Install Piper TTS + British voice (en_GB-alba-medium)
python3 -m venv /opt/announce/venv
/opt/announce/venv/bin/pip install --upgrade pip
/opt/announce/venv/bin/pip install piper-tts

curl -fsSL -o /opt/announce/en_GB-alba-medium.onnx \
  https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alba/medium/en_GB-alba-medium.onnx
curl -fsSL -o /opt/announce/en_GB-alba-medium.onnx.json \
  https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alba/medium/en_GB-alba-medium.onnx.json

cp announce_server.py /opt/announce/announce_server.py
chmod +x /opt/announce/announce_server.py

cp mediamtx.service /etc/systemd/system/mediamtx.service
cp announce-audio.service /etc/systemd/system/announce-audio.service

systemctl daemon-reload
systemctl enable --now mediamtx.service announce-audio.service
