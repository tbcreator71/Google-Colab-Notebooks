"""Local template director. No LLM, audio transcription or remote calls."""
import hashlib
from .director import HEADER_FIELDS, effective_prompt

VERSION="local-director-v1"
CONCERT={
    "concept":"1980s melodic arena-rock concert performance",
    "setting":"Large multi-level concert stage with central performance area, raised drum and synthesizer platforms, guitarist and bassist on opposite sides, audience beyond the stage",
    "wardrobe":"Elegant burgundy and black leather rock outfit",
    "hair_makeup":"Light chestnut wavy hair with honey highlights and smoky eye makeup",
    "lighting":"Electric blue and deep purple stage lighting, crimson accents, white spotlights and atmospheric fog",
    "cast":"Live rock band; six jazz-rock dancers only in explicitly identified chorus sections",
    "camera":"Cinematic concert photography, natural proportions and realistic performance",
    "continuity":"Preserve stage layout, wardrobe and performer identities throughout",
}

SINGING=[
    ("frontal medium close-up","gentle push-in","restrained hand gestures and direct eye contact"),
    ("three-quarter close-up","steady camera","subtle head movement and expressive eyes"),
    ("medium shot","slow lateral movement","controlled upper-body performance"),
    ("frontal close-up","steady camera","intimate emotional expression"),
]
CINEMATIC=[
    ("wide establishing shot","slow push-in","artist in the established environment"),
    ("medium-wide shot","slow lateral tracking","artist and surrounding performance space"),
    ("three-quarter medium shot","gentle arc","artist preparing for the next musical phrase"),
    ("wide shot","slow pullback","artist framed within the established setting"),
]

def preset(name):
    if name=="concert": return dict(CONCERT)
    if name=="custom": return {}
    raise ValueError("Unknown director preset")

def build_plan(packet,artist_name="ALINA",selected=None,variation=0):
    """Build a full valid import envelope, retaining nonselected shots verbatim."""
    if type(variation) is not int or not 0<=variation<=1000000: raise ValueError("Invalid variation")
    timeline=packet["existing_timeline"]
    ids={s["id"] for s in timeline}
    if selected is not None:
        if not isinstance(selected,list) or not selected or any(not isinstance(x,str) or x not in ids for x in selected): raise ValueError("Unknown selected scenes")
        selected=set(selected)
    brief=packet["creative_brief"]
    if not any(brief.get(k,"").strip() for k in ("concept","setting")): raise ValueError("Enter a creative concept or setting first")
    metrics={r["scene"]:r for r in packet["music_analysis"]["scenes"]}
    peak=max((r["mean_energy"] for r in metrics.values()),default=0)
    context=". ".join(brief[k].strip() for k in ("concept","setting","wardrobe","hair_makeup","lighting","cast","props","camera","continuity") if brief.get(k,"").strip())
    avoid=brief.get("exclusions","").strip()
    rows=[]
    for i,scene in enumerate(timeline):
        sid=scene["id"]
        keep=scene.get("locked") or (selected is not None and sid not in selected)
        if keep:
            # Envelope fields are mandatory; actual locked data is restored by validator.
            image=effective_prompt(scene,"image")
            video=effective_prompt(scene,"video")
            if not scene.get("locked") and (not image.strip() or not video.strip() or scene["mode"]=="unclassified"):
                raise ValueError("Complete the full storyboard before selective regeneration")
            rows.append(dict(id=sid,start_frame=scene["start_frame"],end_frame=scene["end_frame"],
                mode=scene["mode"] if scene["mode"]!="unclassified" else "cinematic",
                section=scene.get("section",""),image_prompt=image or "Locked scene",
                video_prompt=video or "Locked scene",framing=scene.get("framing",""),
                camera_motion=scene.get("camera_motion",""),emotion=scene.get("emotion",""),
                performers=scene.get("performers",[]),seed=scene["seed"]%2147483648,references=scene.get("references",{})))
            continue
        metric=metrics[sid]
        activity=metric["vocal_activity"]
        mode=scene["mode"]
        if mode=="unclassified":
            if activity is None: raise ValueError("Upload aligned vocals or classify scenes before automatic direction")
            mode="singing" if activity>=.25 else "cinematic"
        templates=SINGING if mode=="singing" else CINEMATIC
        framing,motion,action=templates[(i+variation)%len(templates)]
        relative=metric["mean_energy"]/peak if peak else 0
        emotion="intense" if relative>=.75 else "reflective" if relative<.35 else "expressive"
        position="opening" if i==0 else "ending" if i==len(timeline)-1 else "middle"
        image=f"{artist_name}, {framing}, {emotion} expression. {context}. Photorealistic music video."
        if mode=="singing":
            image+=" Face clearly visible, unobstructed lips and jaw, microphone below mouth if present."
            video=f"Perform the supplied singing vocals with natural synchronized mouth motion, {action}. {motion}. Preserve identity, wardrobe and keyframe composition."
        else:
            image+=f" {action}. No singing pose."
            video=f"{motion}, natural non-singing movement, {action}. Preserve identity, wardrobe and keyframe composition."
        if avoid: image+=" Avoid: "+avoid
        if brief.get("emotional_arc"): image+=" Overall emotional direction: "+brief["emotional_arc"]
        seed=int(hashlib.sha256(f"{sid}:{variation}".encode()).hexdigest()[:8],16)%2147483648
        rows.append(dict(id=sid,start_frame=scene["start_frame"],end_frame=scene["end_frame"],mode=mode,
            section=scene.get("section") or position,image_prompt=image,video_prompt=video,framing=framing,
            camera_motion=motion,emotion=emotion,performers=[artist_name],seed=seed,references=scene.get("references",{})))
    return {**{k:packet[k] for k in HEADER_FIELDS if k!="scenes"},"scenes":rows}
