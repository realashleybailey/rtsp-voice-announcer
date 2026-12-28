# RTSP Voice Announcer

Lightweight HTTP-to-RTSP voice announcement service for Debian / Proxmox LXC containers, built for Hikvision decoders (`DS-6904UDI(B)`) and NVRs.

It publishes a persistent RTSP stream (`H.264` 1 fps minimal video + continuous `8 kHz` mono `G.711u` / `pcm_mulaw` audio) at `rtsp://<host>:554/announce`. When idle, it streams silence so the decoder stays connected with zero reconnect delay. When an event arrives via HTTP `POST`, it synthesizes speech with **Piper TTS** (`en_GB-alba-medium`) and mixes an optional two-tone chime directly into the live audio stream.

## API

### Queue an Announcement
```bash
curl -X POST http://<host>:8088/announce \
  -H "Content-Type: application/json" \
  -d '{"text": "Someone is at the front door.", "chime": true}'
```

- `text` (string, required): Text to speak.
- `chime` (bool, optional, default `true`): Plays a gentle two-tone chime before speaking.

### Health Check
```bash
curl http://<host>:8088/health
```

## Installation (Debian 13 / Proxmox LXC)

```bash
git clone https://github.com/realashleybailey/rtsp-voice-announcer.git
cd rtsp-voice-announcer
chmod +x install.sh
./install.sh
```

## Decoder Notes (Hikvision DS-6904UDI(B))
1. Add `rtsp://<host>:554/announce` as a URL signal source.
2. Open it in a `288x288` window (can be tucked behind a full-screen window so it stays hidden).
3. Bind your desired HDMI audio output (`AUDIO_OUT_1`–`AUDIO_OUT_4`) to that sub-window.
