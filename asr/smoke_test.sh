#!/bin/bash
# Smoke test: synthesize a two-voice meeting clip, run it through
# remembrancer-asr, and assert both transcription and diarization work.
set -e
cd /tmp
rm -f l1.wav l2.wav l3.wav l4.wav l5.wav clip.wav resp.json
L1="Good morning Mrs Castellan. Today we will update your revocable living trust."
L2="Thank you counselor. I brought the deed for the lake house."
espeak-ng -v en-us -p 55 -s 145 "$L1" -w l1.wav
espeak-ng -v en-gb+f3 -p 95 -s 150 "$L2" -w l2.wav
espeak-ng -v en-us -p 55 -s 145 "$L1" -w l3.wav
espeak-ng -v en-gb+f3 -p 95 -s 150 "$L2" -w l4.wav
espeak-ng -v en-us -p 55 -s 145 "$L1" -w l5.wav
ffmpeg -y -loglevel error -i l1.wav -i l2.wav -i l3.wav -i l4.wav -i l5.wav \
  -filter_complex "[0:a]aresample=44100[a0];[1:a]aresample=44100[a1];[2:a]aresample=44100[a2];[3:a]aresample=44100[a3];[4:a]aresample=44100[a4];[a0][a1][a2][a3][a4]concat=n=5:v=0:a=1" clip.wav
DUR=$(ffprobe -v error -show_entries format=duration -of csv=p=0 clip.wav)
echo "clip built: ${DUR}s"
curl -s -F file=@clip.wav -F diarize=true \
     http://127.0.0.1:8100/v1/audio/transcriptions > resp.json
python3 - <<'PYCHK'
import json
r = json.load(open("/tmp/resp.json"))
segs = r.get("segments", [])
print("diarized flag:", r.get("diarized"), "| utterances:", len(segs))
print(r.get("text", ""))
nspk = len({s["speaker"] for s in segs})
print("distinct speakers:", nspk)
assert nspk >= 2, "diarization did not separate the two voices"
assert "trust" in r.get("text", "").lower(), "transcription missed known vocabulary"
print("SMOKE PASS")
PYCHK