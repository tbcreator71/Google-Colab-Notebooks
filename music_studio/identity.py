"""CPU-only face enrollment for authorized artist references; no automatic acceptance threshold."""
import math
import os
import threading
import urllib.request
import uuid
from pathlib import Path
from .store import digest

VERSION="yunet-sface-enrollment-v1"
MODELS={
    "face_detection_yunet_2023mar.onnx":("face_detection_yunet",232589,"8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx":("face_recognition_sface",38696353,"0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
def install_models(root,log=print):
    root=Path(root).resolve()
    if root.is_relative_to(Path("/content/drive")):
        raise ValueError("Identity model weights must stay on local SSD")
    root.mkdir(parents=True,exist_ok=True)
    for name,(folder,size,sha) in MODELS.items():
        path=root/name
        if path.is_file() and path.stat().st_size==size and digest(path)==sha: continue
        url=f"https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/{folder}/{name}"
        partial=root/(name+"."+uuid.uuid4().hex+".partial")
        log("Downloading verified identity model "+name)
        try:
            with urllib.request.urlopen(url,timeout=60) as response,partial.open("wb") as stream:
                remaining=size
                while remaining:
                    data=response.read(min(1024*1024,remaining))
                    if not data: break
                    stream.write(data)
                    remaining-=len(data)
                if response.read(1): raise ValueError("Unexpected identity weight size")
            if partial.stat().st_size!=size or digest(partial)!=sha:
                raise ValueError("Identity model verification failed: "+name)
            os.replace(partial,path)
        finally:
            partial.unlink(missing_ok=True)
    return {name:sha for name,(_,_,sha) in MODELS.items()}

class FaceEngine:
    def __init__(self,root,log=print):
        self.root=Path(root)
        self.log=log
        self.lock=threading.Lock()
        self.detector=None
        self.recognizer=None

    def _load(self):
        if self.detector is not None and self.recognizer is not None: return
        import cv2
        install_models(self.root,self.log)
        detector=cv2.FaceDetectorYN.create(str(self.root/"face_detection_yunet_2023mar.onnx"),"", (320,320),0.85,0.3,5000)
        recognizer=cv2.FaceRecognizerSF.create(str(self.root/"face_recognition_sface_2021dec.onnx"),"")
        self.detector,self.recognizer=detector,recognizer

    def inspect(self,path):
        import cv2
        import numpy as np
        from PIL import Image,ImageOps
        with Image.open(path) as source:
            image=ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1600,1600))
            im=cv2.cvtColor(np.array(image),cv2.COLOR_RGB2BGR)
        h,w=im.shape[:2]
        with self.lock:
            self._load()
            self.detector.setInputSize((w,h))
            _,rows=self.detector.detect(im)
            faces=[]
            for row in ([] if rows is None else rows):
                x,y,bw,bh=map(float,row[:4])
                if min(bw,bh)<=0: continue
                box=[max(0.,x/w),max(0.,y/h),min(1.,(x+bw)/w),min(1.,(y+bh)/h)]
                aligned=self.recognizer.alignCrop(im,row)
                feature=self.recognizer.feature(aligned).reshape(-1).astype(float)
                norm=float(np.linalg.norm(feature))
                if not math.isfinite(norm) or norm<1e-8: continue
                blur=float(cv2.Laplacian(cv2.cvtColor(aligned,cv2.COLOR_BGR2GRAY),cv2.CV_64F).var())
                faces.append({"box":box,"pixels":min(bw,bh),"confidence":float(row[-1]),"sharpness":blur,"feature":(feature/norm).tolist()})
        return faces

def enrollment_face(faces):
    if len(faces)!=1: raise ValueError("Enrollment requires exactly one detectable face; choose a clear single-person portrait")
    face=faces[0]
    if face["pixels"]<96: raise ValueError("Enrollment face is too small; choose a closer portrait")
    if face["sharpness"]<35: raise ValueError("Enrollment face appears blurred; choose a sharper portrait")
    feature=face["feature"]
    if not feature or not all(math.isfinite(x) for x in feature): raise ValueError("Invalid facial embedding")
    return face

def cosine(a,b):
    if len(a)!=len(b) or not a: raise ValueError("Incompatible embeddings")
    return sum(x*y for x,y in zip(a,b))
