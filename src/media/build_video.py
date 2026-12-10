import json
import os
import subprocess

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + r.stderr[-800:])
    return r.stdout

def scene_clip(png, seconds, index, out):
    frames = int(seconds * 30)
    motion = index % 4
    
    if motion == 0:
        z, x, y = "min(zoom+0.0008,1.08)", "iw/2-(iw/zoom/2) - (on*1.5)", "ih/2-(ih/zoom/2)"
    elif motion == 1:
        z, x, y = "if(eq(on,1),1.08,max(zoom-0.0008,1.0))", "iw/2-(iw/zoom/2) + (on*1.5)", "ih/2-(ih/zoom/2)"
    elif motion == 2:
        z, x, y = "min(zoom+0.0008,1.08)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2) + (on*1.5)"
    else:
        z, x, y = "if(eq(on,1),1.08,max(zoom-0.0008,1.0))", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2) - (on*1.5)"

    fade_dur = 0.4
    fade_out_start = max(0.0, seconds - fade_dur)
    vf = (
        "scale=2160:3840," 
        f"zoompan=z='{z}':x='{x}':y='{y}'"
        f":d={frames}:s=1080x1920:fps=30,"
        f"fade=t=in:st=0:d={fade_dur},fade=t=out:st={fade_out_start}:d={fade_dur},format=yuv420p"
    )
    # ULTRAFAST preset and THREADS 0 (Use all cores)
    run(["ffmpeg", "-y", "-i", png, "-vf", vf, "-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast", "-threads", "0", "-crf", "24", "-r", "30", out])
