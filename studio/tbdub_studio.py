import os,sys,time,uuid,threading,subprocess,queue,signal,base64,hmac,json,hashlib,shutil
from pathlib import Path
from fastapi import FastAPI,Request,HTTPException,UploadFile,File,Form
from fastapi.responses import HTMLResponse,FileResponse
from pydantic import BaseModel
ROOT=Path(os.environ['TBDUB_ARCHIVE'])
WORK=Path(os.environ.get('TBDUB_WORK','/content/tbdub-work'))
REPO=Path('/content/TBDub')
PY=Path('/content/tbdub-env/bin/python')
W=WORK/'checkpoints'
JOBS=WORK/'web-jobs'; JOBS.mkdir(parents=True,exist_ok=True)
password=os.environ.get('TBDUB_PASSWORD','')
app=FastAPI()
lock=threading.Lock()
state={'status':'idle','stage':'Ready','job_id':None,'started':None,'elapsed':0,'logs':['Studio ready. Waiting for a sample.'],'files':[]}
cancel=threading.Event()
public_jobs=set()
def log(s):
    line=time.strftime('%H:%M:%S ')+str(s)
    state['logs'].append(line)
    state['logs']=state['logs'][-500:]
    print(line,flush=True)
    if state['job_id']:
        try:
            with (JOBS/state['job_id']/'job.log').open('a') as f: f.write(line+'\n')
        except OSError as e: print('Log write failed:',e,flush=True)
def run(*args,cwd=None,timeout=7200):
    log('+ '+' '.join(map(str,args)))
    with subprocess.Popen(list(map(str,args)),cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1,start_new_session=True) as p:
        q=queue.Queue()
        def reader():
            try:
                for line in p.stdout: q.put(line.rstrip())
            finally: q.put(None)
        threading.Thread(target=reader,daemon=True).start()
        start=last=time.monotonic()
        try:
            while True:
                now=time.monotonic()
                if cancel.is_set(): raise InterruptedError('Cancelled by user')
                if now-start>timeout: raise TimeoutError('Command timeout')
                try:
                    line=q.get(timeout=1)
                    if line is None: break
                    log(line)
                except queue.Empty: pass
                if now-last>=15:
                    log(f'Process active: {now-start:.0f}s elapsed (not measured progress)'); last=now
            if p.wait(timeout=30): raise RuntimeError(f'Command failed: {args[0]}')
        finally:
            if p.poll() is None: os.killpg(p.pid,signal.SIGKILL); p.wait()
def sha(p):
    with open(p,'rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()
def copy_checked(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    tmp=dst.with_name(dst.name+'.partial')
    shutil.copyfile(src,tmp)
    if sha(src)!=sha(tmp): raise IOError('Copy integrity failure')
    tmp.replace(dst)
def duration(p):
    return float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','csv=p=0',str(p)],text=True,timeout=30))
def stream_duration(p,kind):
    data=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams',kind+':0','-show_entries','stream=duration:format=duration','-of','json',str(p)],text=True,timeout=30))
    streams=data.get('streams',[])
    if not streams: raise ValueError(f'No {kind} stream in input')
    value=streams[0].get('duration')
    if value in (None,'N/A'): value=data.get('format',{}).get('duration')
    seconds=float(value)
    if not __import__('math').isfinite(seconds) or seconds<=0: raise ValueError('Invalid media duration')
    return seconds
def effective_duration(requested,start,video_seconds,audio_seconds,mix_seconds):
    available=min(requested,video_seconds-start,audio_seconds-start,mix_seconds-start)
    frames=__import__('math').floor(available*25+1e-7)
    if frames<1: raise ValueError('No complete frame in the selected common audio/video interval')
    return frames/25
@app.middleware('http')
async def auth(request:Request,call_next):
    expected='Basic '+base64.b64encode(('studio:'+password).encode()).decode()
    if password and not hmac.compare_digest(request.headers.get('authorization',''),expected):
        return HTMLResponse('Authentication required',401,headers={'WWW-Authenticate':'Basic realm="TBDub Studio"'})
    # Reject browser cross-origin state-changing requests.
    if request.method=='POST' and request.headers.get('sec-fetch-site')=='cross-site':
        return HTMLResponse('Cross-origin request rejected',403)
    return await call_next(request)
def safe_drive(value):
    if not password: raise ValueError('Drive path access requires password protection. Upload the input files instead.')
    p=Path(value).resolve()
    if not p.is_relative_to(Path('/content/drive/MyDrive').resolve()) or not p.is_file(): raise ValueError('Select an existing file in MyDrive')
    return p
async def upload_to(file,dest):
    size=0
    with dest.open('wb') as f:
        while chunk:=await file.read(1024*1024):
            size+=len(chunk)
            if size>2*1024**3: raise ValueError('Upload limit: 2 GiB; use Drive path for larger files')
            f.write(chunk)
    await file.close()

# Persistent project inputs and completed sample revisions. Only authenticated sessions
# may enumerate or open projects from a previous runtime.
PROJECTS=ROOT/'projects'
PROJECTS.mkdir(parents=True,exist_ok=True)
LOCAL_PROJECTS=WORK/'projects'
LOCAL_PROJECTS.mkdir(exist_ok=True)
def require_private():
    if not password: raise HTTPException(403,'Enable password in cell 5 to use persistent projects')
def project_path(pid):
    if not __import__('re').fullmatch('[a-f0-9]{32}',pid): raise HTTPException(404)
    p=PROJECTS/pid
    if not (p/'project.json').is_file(): raise HTTPException(404,'Project not found')
    return p
def atomic_json(path,value):
    tmp=path.with_name(path.name+'.partial')
    tmp.write_text(json.dumps(value,indent=2))
    tmp.replace(path)
def read_project(pid):
    p=project_path(pid)
    return json.loads((p/'project.json').read_text())
asset_checks={}
def restore_asset(pid,entry):
    p=project_path(pid)/entry['file']
    dst=LOCAL_PROJECTS/pid/entry['file']
    def fingerprint():
        st=dst.stat();return (st.st_size,st.st_mtime_ns,entry['sha256'])
    if dst.is_file() and asset_checks.get(str(dst))==fingerprint(): return dst
    if not dst.is_file() or dst.stat().st_size!=entry['bytes'] or sha(dst)!=entry['sha256']:
        copy_checked(p,dst)
    if sha(dst)!=entry['sha256']: raise IOError('Project asset integrity mismatch')
    asset_checks[str(dst)]=fingerprint()
    return dst
@app.get('/projects')
def projects():
    require_private()
    items=[]
    for p in PROJECTS.iterdir():
        try:
            if (p/'project.json').is_file():
                m=read_project(p.name)
                items.append(m)
        except Exception: continue
    return sorted(items,key=lambda m:m['created'],reverse=True)

# Independent progress per project creation request; browser upload is measured separately.
project_progress={}
progress_lock=threading.Lock()
def project_update(rid,**values):
    with progress_lock:
        project_progress.setdefault(rid,{}).update(values,updated=time.time())
def project_transfer(rid,stage,role,done,total,started):
    elapsed=max(time.monotonic()-started,0.001)
    speed=done/elapsed
    project_update(rid,stage=stage,role=role,done=done,total=total,speed=speed,eta=(total-done)/speed if total and speed>0 else None)
def project_copy(rid,role,src,dst,stage):
    dst.parent.mkdir(parents=True,exist_ok=True)
    tmp=dst.with_name(dst.name+'.partial')
    total=src.stat().st_size;done=0;started=time.monotonic()
    digest=hashlib.sha256()
    project_transfer(rid,stage,role,0,total,started)
    with src.open('rb') as f,tmp.open('wb') as out:
        while chunk:=f.read(4*1024*1024):
            out.write(chunk);digest.update(chunk);done+=len(chunk)
            project_transfer(rid,stage,role,done,total,started)
    project_update(rid,stage='Verifying '+stage,role=role,done=0,total=total,speed=None,eta=None)
    check=hashlib.sha256();done=0;started=time.monotonic()
    with tmp.open('rb') as f:
        while chunk:=f.read(4*1024*1024):
            check.update(chunk);done+=len(chunk)
            project_transfer(rid,'Verifying '+stage,role,done,total,started)
    if done!=total or check.digest()!=digest.digest(): raise IOError('Copy integrity failure')
    tmp.replace(dst)
    return digest.hexdigest()
async def project_upload(rid,role,file,dest):
    total=file.size or 0;done=0;started=time.monotonic();digest=hashlib.sha256()
    project_transfer(rid,'Staging uploaded file to SSD',role,0,total,started)
    with dest.open('wb') as f:
        while chunk:=await file.read(4*1024*1024):
            done+=len(chunk)
            if done>2*1024**3: raise ValueError('Upload limit: 2 GiB; use Drive path for larger files')
            await __import__('asyncio').to_thread(f.write,chunk)
            digest.update(chunk)
            project_transfer(rid,'Staging uploaded file to SSD',role,done,total,started)
    await file.close()
    return digest.hexdigest()
@app.get('/projects/progress/{rid}')
def project_creation_progress(rid:str):
    require_private()
    if not __import__('re').fullmatch('[a-f0-9]{32}',rid): raise HTTPException(400,'Invalid request ID')
    with progress_lock: return dict(project_progress.get(rid,{'stage':'Waiting for upload / server request','done':0,'total':0}))


UPLOAD_ROOT=WORK/'project-uploads';UPLOAD_ROOT.mkdir(parents=True,exist_ok=True)
UPLOAD_CHUNK=8*1024*1024
UPLOAD_MAX=10*1024**3
upload_guard=threading.Lock()
class UploadInit(BaseModel):
    name:str
    size:int
    fingerprint:str
class UploadFinish(BaseModel):
    size:int
def upload_dir(uid):
    if not __import__('re').fullmatch('[a-f0-9]{32}',uid): raise HTTPException(400,'Invalid upload ID')
    return UPLOAD_ROOT/uid
def upload_manifest(uid):
    p=upload_dir(uid)/'upload.json'
    if not p.is_file(): raise HTTPException(404,'Upload session expired; select the file again')
    return json.loads(p.read_text())
def upload_offset(uid):
    p=upload_dir(uid)/'data.partial'
    return p.stat().st_size if p.is_file() else 0
@app.post('/uploads/init')
def init_upload(req:UploadInit):
    require_private()
    if not 0<req.size<=UPLOAD_MAX or not __import__('re').fullmatch('[a-f0-9]{64}',req.fingerprint): raise HTTPException(400,'Invalid file size or fingerprint; maximum 10 GiB per file')
    with upload_guard:
        for p in UPLOAD_ROOT.glob('*/upload.json'):
            try:
                m=json.loads(p.read_text())
                if m['fingerprint']==req.fingerprint and m['size']==req.size and m['name']==req.name and not m.get('consumed'):
                    return {'id':m['id'],'offset':upload_offset(m['id']),'sealed':m.get('sealed',False),'chunk_size':UPLOAD_CHUNK}
            except (OSError,ValueError,KeyError): continue
        if shutil.disk_usage(WORK).free<req.size+1024**3: raise HTTPException(507,'Insufficient local storage')
        uid=uuid.uuid4().hex;d=upload_dir(uid);d.mkdir()
        atomic_json(d/'upload.json',{'id':uid,'name':req.name[:255],'size':req.size,'fingerprint':req.fingerprint,'sealed':False})
        return {'id':uid,'offset':0,'sealed':False,'chunk_size':UPLOAD_CHUNK}
@app.get('/uploads/{uid}')
def upload_status(uid:str):
    require_private()
    with upload_guard:
        m=upload_manifest(uid)
        return {'offset':upload_offset(uid),'sealed':m.get('sealed',False),'size':m['size']}
@app.post('/uploads/{uid}/chunk')
async def upload_chunk(uid:str,request:Request,offset:int):
    require_private()
    # Read at most one bounded chunk even if a client supplies an incorrect Content-Length.
    length=int(request.headers.get('content-length','0'))
    if length<=0 or length>UPLOAD_CHUNK: raise HTTPException(413,'Chunk must be 1–8 MiB')
    data=bytearray()
    async for piece in request.stream():
        data.extend(piece)
        if len(data)>UPLOAD_CHUNK: raise HTTPException(413,'Chunk too large')
    if len(data)!=length: raise HTTPException(400,'Incomplete chunk')
    expected=request.headers.get('x-chunk-sha256','')
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(),expected): raise HTTPException(400,'Chunk checksum mismatch')
    def append():
        with upload_guard:
            m=upload_manifest(uid);current=upload_offset(uid)
            if m.get('sealed') or m.get('consumed'): raise HTTPException(409,'Upload already finalized')
            if current!=offset: raise HTTPException(409,detail={'offset':current})
            if current+len(data)>m['size']: raise HTTPException(400,'Chunk exceeds declared file size')
            with (upload_dir(uid)/'data.partial').open('ab') as f:f.write(data)
            return {'offset':current+len(data)}
    return await __import__('asyncio').to_thread(append)
@app.post('/uploads/{uid}/finish')
def finish_upload(uid:str,req:UploadFinish):
    require_private()
    with upload_guard:
        m=upload_manifest(uid)
        if req.size!=m['size'] or upload_offset(uid)!=m['size']: raise HTTPException(409,'Upload incomplete')
        m['sealed']=True;atomic_json(upload_dir(uid)/'upload.json',m)
        return {'id':uid,'size':m['size']}
def sealed_upload(uid):
    m=upload_manifest(uid);p=upload_dir(uid)/'data.partial'
    if not m.get('sealed') or m.get('consumed') or not p.is_file() or p.stat().st_size!=m['size']: raise ValueError('Upload not complete; select the file again')
    return p
def consume_upload(uid):
    # Only delete temporary upload bytes after project inputs have been verified and committed.
    if uid:
        with upload_guard:
            shutil.rmtree(upload_dir(uid),ignore_errors=True)
def make_test_video(rid,src,dst,height,seconds):
    # Test project only, original file stays unchanged until temporary upload is consumed.
    # Retain frame rate and original aspect ratio; take the initial interval.
    project_update(rid,stage='Preparing reduced test video',role='video',done=0,total=0,speed=None,eta=None)
    cmd=['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(src),'-map','0:v:0','-map','0:a:0?']
    if seconds:cmd+=['-t',str(seconds)]
    if height:cmd+=['-vf',f"scale=-2:min(ih\\,{height})"]
    cmd+=['-c:v','libx264','-preset','fast','-crf','23','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k','-movflags','+faststart',str(dst)]
    subprocess.run(cmd,check=True,timeout=3600)
    return sha(dst)

@app.post('/projects')
async def create_project(name:str=Form(...),video:UploadFile|None=File(None),song:UploadFile|None=File(None),vocals:UploadFile|None=File(None),video_path:str=Form(''),song_path:str=Form(''),vocals_path:str=Form(''),request_id:str=Form(''),video_upload_id:str=Form(''),song_upload_id:str=Form(''),vocals_upload_id:str=Form(''),test_height:int=Form(0),test_seconds:int=Form(0),local_test:bool=Form(False)):
    require_private()
    if test_height not in (0,360,480,720,1080) or test_seconds not in (0,15,30,60): raise HTTPException(400,'Invalid test reduction settings')
    if not name.strip() or len(name)>120: raise HTTPException(400,'Enter a project name of 1–120 characters')
    if not lock.acquire(False): raise HTTPException(409,'Another operation is active')
    rid=request_id or uuid.uuid4().hex
    if not __import__('re').fullmatch('[a-f0-9]{32}',rid):
        lock.release();raise HTTPException(400,'Invalid request ID')
    pid=uuid.uuid4().hex; local=LOCAL_PROJECTS/pid
    dest=PROJECTS/pid
    project_update(rid,status='running',stage='Preparing project',started=time.time(),done=0,total=0)
    try:
        local.mkdir()
        assets={}
        for role,upload,path,kind,uid in [('video',video,video_path,'v',video_upload_id),('song',song,song_path,'a',song_upload_id),('vocals',vocals,vocals_path,'a',vocals_upload_id)]:
            target=local/(role+'.media')
            if uid: digest=await __import__('asyncio').to_thread(project_copy,rid,role,sealed_upload(uid),target,'Staging uploaded file to SSD')
            elif upload and upload.filename: digest=await project_upload(rid,role,upload,target)
            elif path.strip(): digest=await __import__('asyncio').to_thread(project_copy,rid,role,safe_drive(path.strip()),target,'Copying Drive input to SSD')
            elif role=='video': raise ValueError('Video is required')
            else: continue
            if role=='video' and local_test:
                project_update(rid,stage='Normalizing local test recording',role='video',done=0,total=0,speed=None,eta=None)
                reduced=local/'normalized-test.mp4'
                await __import__('asyncio').to_thread(subprocess.run,['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(target),'-map','0:v:0','-map','0:a:0?','-vf','fps=25','-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k','-movflags','+faststart',str(reduced)],check=True,timeout=3600)
                reduced.replace(target);digest=await __import__('asyncio').to_thread(sha,target)
            elif role=='video' and (test_height or test_seconds):
                reduced=local/'test-video.mp4'
                digest=await __import__('asyncio').to_thread(make_test_video,rid,target,reduced,test_height,test_seconds)
                reduced.replace(target)
            project_update(rid,stage='Inspecting media',role=role,done=0,total=0,speed=None,eta=None)
            seconds=await __import__('asyncio').to_thread(stream_duration,target,kind)
            assets[role]={'file':target.name,'bytes':target.stat().st_size,'sha256':digest,'duration':seconds}
        if 'song' not in assets:
            # Original video's soundtrack is the fallback master.
            stream_duration(local/'video.media','a')
        m={'schema':1,'id':pid,'name':name.strip(),'created':time.time(),'assets':assets,'test_reduction':{'height':test_height,'seconds':test_seconds,'local':local_test} if test_height or test_seconds or local_test else None}
        dest.mkdir()
        for role,entry in assets.items():
            digest=await __import__('asyncio').to_thread(project_copy,rid,role,local/entry['file'],dest/entry['file'],'Saving to Google Drive')
            if digest!=entry['sha256']: raise IOError('Project asset integrity mismatch')
        atomic_json(dest/'project.json',m)
        for uid in (video_upload_id,song_upload_id,vocals_upload_id):
            if uid: consume_upload(uid)
        project_update(rid,status='complete',stage='Project saved',project_id=pid,done=1,total=1,speed=None,eta=0)
        return m
    except Exception as e:
        project_update(rid,status='failed',stage='Project creation failed',error=str(e),eta=None)
        shutil.rmtree(local,ignore_errors=True)
        if dest.exists() and not (dest/'project.json').exists(): shutil.rmtree(dest,ignore_errors=True)
        raise HTTPException(400,str(e))
    finally: lock.release()
@app.get('/projects/{pid}/results')
def project_results(pid:str):
    require_private(); project_path(pid)
    items=[]
    for p in (ROOT/'results').glob('*/complete.json'):
        try:
            m=json.loads(p.read_text())
            if m.get('project_id')==pid:
                m['job_id']=p.parent.name; items.append(m)
        except Exception: continue
    return sorted(items,key=lambda m:m.get('created',0),reverse=True)


# Frame-based timeline on original CFR video, not the 25 FPS inference sample.
from fractions import Fraction
def video_info(p):
    data=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=avg_frame_rate,r_frame_rate,nb_frames,width,height,duration','-of','json',str(p)],text=True,timeout=60))['streams'][0]
    fps=Fraction(data['avg_frame_rate'])
    if fps<=0: raise ValueError('Invalid video frame rate')
    # Decode timestamps to validate CFR and obtain real frame count, not a duration estimate.
    raw=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','frame=best_effort_timestamp_time','-of','json',str(p)],text=True,timeout=600)
    times=[float(f['best_effort_timestamp_time']) for f in json.loads(raw)['frames']]
    if not times: raise ValueError('No decodable video frames')
    if abs(times[0])>0.002: raise ValueError('Video timestamps do not start at zero; normalize source first')
    if any(abs((t-times[0])-i/float(fps))>0.002 for i,t in enumerate(times)): raise ValueError('Non-constant frame timestamps detected; convert VFR before importing')
    return {'fps_num':fps.numerator,'fps_den':fps.denominator,'frames':len(times),'width':data['width'],'height':data['height']}
def make_scenes(cuts,total):
    bounds=sorted(set([0,total]+[int(x) for x in cuts if 0<int(x)<total]))
    return [{'id':uuid.uuid4().hex,'start_frame':a,'end_frame':b,'selected':False} for a,b in zip(bounds,bounds[1:])]
def validate_timeline(t):
    cursor=0
    ids=set()
    for scene in t['scenes']:
        a,b=scene['start_frame'],scene['end_frame']
        if type(a)!=int or type(b)!=int or a!=cursor or b<=a or b>t['video']['frames'] or scene['id'] in ids: raise ValueError('Timeline must cover every original frame exactly once')
        ids.add(scene['id']);cursor=b
    if cursor!=t['video']['frames']: raise ValueError('Timeline does not cover original video')
    return t
def timeline_path(pid): return project_path(pid)/'timeline.json'
def read_timeline(pid):
    p=timeline_path(pid)
    if not p.is_file(): return None
    t=validate_timeline(json.loads(p.read_text()))
    if t['video_sha256']!=read_project(pid)['assets']['video']['sha256']: raise ValueError('Timeline source identity mismatch')
    return t
def save_timeline(pid,t):
    validate_timeline(t);t['revision']=uuid.uuid4().hex
    atomic_json(timeline_path(pid),t)
    return t
def scene_dir(pid):
    p=LOCAL_PROJECTS/pid/'thumbs';p.mkdir(parents=True,exist_ok=True);return p
@app.get('/projects/{pid}/timeline')
def get_timeline(pid:str):
    require_private()
    return read_timeline(pid)
@app.post('/projects/{pid}/detect')
def detect(pid:str,threshold:float=Form(27.0),min_frames:int=Form(12)):
    require_private()
    if not (1<=threshold<=100 and 1<=min_frames<=300): raise HTTPException(400,'Invalid scene detection settings')
    if not lock.acquire(False): raise HTTPException(409,'Another operation is active')
    try:
        if read_timeline(pid) is not None: raise HTTPException(409,'Timeline already exists; edit it instead')
        pm=read_project(pid);video=restore_asset(pid,pm['assets']['video'])
        info=video_info(video)
        from scenedetect import open_video,SceneManager,ContentDetector
        reader=open_video(str(video)); manager=SceneManager()
        manager.add_detector(ContentDetector(threshold=threshold,min_scene_len=min_frames))
        manager.detect_scenes(video=reader)
        cuts=[a.get_frames() for a,b in manager.get_scene_list()]
        t={'schema':1,'video_sha256':pm['assets']['video']['sha256'],'video':info,'scenes':make_scenes(cuts,info['frames']),'detector':{'threshold':threshold,'min_frames':min_frames}}
        return save_timeline(pid,t)
    except HTTPException: raise
    except Exception as e: raise HTTPException(400,str(e))
    finally: lock.release()

analysis_state={'status':'idle','pid':None,'stage':'Ready','done':0,'total':0,'error':None}
def apply_scene_suggestions(t,reference):
    fps=t['video']['fps_num']/t['video']['fps_den']
    target_id=reference['id'] if reference else None
    for scene in t['scenes']:
        seconds=(scene['end_frame']-scene['start_frame'])/fps
        annotation=scene.get('target',{})
        recommended=(annotation.get('id')==target_id and annotation.get('label')=='target') if reference else scene.get('analysis',{}).get('label')=='candidate'
        eligible=.1<=seconds<=15
        preview=scene.get('face_preview',{})
        index=preview.get('suggested_index')
        manual_face=scene.get('manual_face')
        scene['selected']=bool(eligible and scene.get('selection_override',recommended) and (manual_face or index is not None))
        scene['selected_face']=index if scene['selected'] and not manual_face else None
    t['auto_selection_initialized']=True
    return t

def analyze_scenes(pid,mode='balanced',redetect=False,expected_revision=None):
    pm=read_project(pid);video=restore_asset(pid,pm['assets']['video'])
    old=read_timeline(pid)
    if old and redetect and old['revision']!=expected_revision: raise ValueError('Timeline changed; reload')
    if not old or redetect:
        analysis_state.update(stage='Detecting shot boundaries',done=0,total=0)
        info=video_info(video)
        from scenedetect import open_video,SceneManager,AdaptiveDetector
        reader=open_video(str(video));manager=SceneManager()
        ratio,minimum,seconds={'sensitive':(2.5,12,0.35),'balanced':(3.2,18,0.65),'conservative':(4.0,24,1.0)}[mode]
        fps=info['fps_num']/info['fps_den']
        manager.add_detector(AdaptiveDetector(adaptive_threshold=ratio,min_content_val=minimum,min_scene_len=max(1,round(seconds*fps)),window_width=2))
        def on_cut(frame,number):
            if cancel.is_set(): raise InterruptedError('Analysis cancelled')
            analysis_state.update(done=min(int(number),info['frames']),total=info['frames'])
        manager.detect_scenes(video=reader,callback=on_cut)
        cuts=[a.get_frames() for a,b in manager.get_scene_list()]
        t={'schema':1,'video_sha256':pm['assets']['video']['sha256'],'video':info,'scenes':make_scenes(cuts,info['frames']),'detector':{'method':'adaptive','mode':mode,'adaptive_threshold':ratio,'min_content_val':minimum,'min_scene_seconds':seconds}}
    else:
        t=old
    if old and redetect:
        previous={(z['start_frame'],z['end_frame']):z for z in old['scenes']}
        for z in t['scenes']:
            p=previous.get((z['start_frame'],z['end_frame']))
            if p:
                for key in ('selection_override','manual_face'):
                    if key in p:z[key]=p[key]
    import cv2
    detector,recognizer=face_models()
    backend='yunet-sface'
    reference=read_target(pid)
    if reference and reference['source_sha256']!=t['video_sha256']:raise ValueError('Reference belongs to a different video')
    cap=cv2.VideoCapture(str(video))
    if not cap.isOpened(): raise RuntimeError('Cannot decode video for scene analysis')
    fps=t['video']['fps_num']/t['video']['fps_den']
    analysis_state.update(stage='Creating thumbnails and checking visible faces',done=0,total=len(t['scenes']))
    try:
        # Sampling 5–12 evenly distributed frames per shot avoids single-frame guesses.
        for i,x in enumerate(t['scenes']):
            if cancel.is_set(): raise InterruptedError('Analysis cancelled')
            a,b=x['start_frame'],x['end_frame'];count=b-a
            samples=sorted(set(a+round((count-1)*j/max(1,min(11,count-1))) for j in range(min(12,count))))
            hits=multi=decoded=0;best=None;best_score=-1;mid=(a+b-1)//2
            best_faces=[];best_frame=mid;best_index=None
            matches=[];uncertain=other=0;best_target=None;best_target_score=-1
            for f in samples:
                cap.set(cv2.CAP_PROP_POS_FRAMES,f);ok,im=cap.read()
                if not ok: continue
                decoded+=1
                found=detect_faces(im,detector,recognizer)
                sizes=[(f['box'][2]-f['box'][0])*(f['box'][3]-f['box'][1]) for f in found if f['box'][2]-f['box'][0]>=.075 and f['box'][3]-f['box'][1]>=.10]
                hits+=bool(sizes);multi+=len(sizes)>1
                score=(max(sizes) if sizes else 0)*10-abs(f-mid)/max(1,count)*.1
                if score>best_score:
                    best_score=score;best=im;best_faces=found;best_frame=f
                if reference:
                    face,match_label,confidence=pick_match(found,reference['refs'])
                    if face:
                        matches.append({'frame':f,'box':face['box'],'score':round(confidence,3)});other+=max(0,len(found)-1)
                        if confidence>best_target_score:best_target_score=confidence;best_target=(im,found,f,next(j for j,z in enumerate(found) if z is face))
                    elif match_label=='uncertain':uncertain+=1
            if best_target is not None:
                best,best_faces,best_frame,best_index=best_target
            elif not reference and len(best_faces)==1:best_index=0
            manual_choice=x.get('manual_face')
            if manual_choice and a<=manual_choice['frame']<b:
                try:
                    im=read_frame(cap,manual_choice['frame'])
                    best=im;best_frame=manual_choice['frame'];best_faces=detect_faces(im,detector,recognizer)
                    matched,_,_=pick_match(best_faces,reference['refs']) if reference else (best_faces[0] if len(best_faces)==1 else None,None,None)
                    best_index=next((j for j,z in enumerate(best_faces) if z is matched),None)
                except RuntimeError:
                    pass
            if best is not None:
                h,w=best.shape[:2];thumb=cv2.resize(best,(480,max(1,round(h*480/w))),interpolation=cv2.INTER_AREA)
                thumb_key=uuid.uuid4().hex
                p=scene_dir(pid)/(thumb_key+'.jpg');tmp=p.with_name(uuid.uuid4().hex+'.jpg')
                if cv2.imwrite(str(tmp),thumb,[cv2.IMWRITE_JPEG_QUALITY,85]):
                    tmp.replace(p)
                    archived=project_path(pid)/'thumbnails'/p.name;archived.parent.mkdir(exist_ok=True)
                    shutil.copyfile(p,archived)
                    x['face_preview']={'key':thumb_key,'frame':best_frame,'faces':[{'box':z['box']} for z in best_faces],'suggested_index':best_index}
            ratio=hits/max(1,decoded);duration=count/fps
            label='unknown' if decoded==0 else ('multiple' if multi else ('candidate' if ratio>=.6 and .8<=duration<=15 else ('review' if hits else 'no_face')))
            x['analysis']={'label':label,'samples':decoded,'face_samples':hits,'multiple_samples':multi,'backend':backend,'face_ratio':round(ratio,2)}
            if reference:
                match_ratio=len(matches)/max(1,len(samples));missing=len(samples)-decoded
                match_label='target' if match_ratio>=.8 and not uncertain and not missing and .1<=duration<=15 else ('review' if matches or uncertain or missing else 'absent')
                x['target']={'id':reference['id'],'label':match_label,'samples':len(samples),'matches':matches,'ratio':round(match_ratio,2),'other_faces':other,'uncertain':uncertain}
                # Preserve manual selections when refreshing recommendations.
            # Recommendations are not approvals.
            analysis_state.update(done=i+1,total=len(t['scenes']))
    finally:
        cap.release()
    if old and redetect:
        history=project_path(pid)/'timeline-history';history.mkdir(exist_ok=True)
        atomic_json(history/(old['revision']+'.json'),old)
        # Exact boundary matches retain IDs and selections so approved versions stay linked.
        previous={(x['start_frame'],x['end_frame']):x for x in old['scenes']}
        for x in t['scenes']:
            p=previous.get((x['start_frame'],x['end_frame']))
            if p:
                x['id']=p['id']
                if 'selection_override' in p:x['selection_override']=p['selection_override']
                if 'manual_face' in p:x['manual_face']=p['manual_face']
    apply_scene_suggestions(t,reference)
    return save_timeline(pid,t)
class AnalysisRequest(BaseModel):
    mode:str='balanced'
    redetect:bool=False
    revision:str|None=None
@app.get('/projects/{pid}/analysis')
def analysis_status(pid:str):
    require_private()
    return dict(analysis_state) if analysis_state['pid']==pid else {'status':'idle'}
@app.post('/projects/{pid}/analysis')
def start_analysis(pid:str,req:AnalysisRequest):
    require_private()
    if req.mode not in ('balanced','sensitive','conservative'):raise HTTPException(400,'Unknown detection mode')
    if not lock.acquire(False):raise HTTPException(409,'Another operation is active')
    cancel.clear()
    analysis_state.update(status='running',pid=pid,stage='Restoring source',done=0,total=0,error=None)
    state.update(status='running',stage='Analyzing scenes',job_id=None,started=time.monotonic(),elapsed=0,logs=[],files=[],effective_duration=None,archive_path=None,file_sizes={})
    def worker():
        try:
            analyze_scenes(pid,req.mode,req.redetect,req.revision)
            analysis_state.update(status='complete',stage='Analysis complete')
            state.update(status='complete',stage='Scene analysis complete')
        except Exception as e:
            analysis_state.update(status='failed',error=str(e),stage='Analysis stopped')
            state.update(status='failed',stage='Scene analysis stopped');log(str(e))
        finally:
            state['elapsed']=time.monotonic()-state['started'];lock.release()
    threading.Thread(target=worker,daemon=True).start()
    return {'started':True}
@app.get('/projects/{pid}/source')
def preview_source(pid:str):
    require_private()
    # Read the saved original directly, no GPU or additional transcoding.
    pm=read_project(pid);entry=pm['assets']['video']
    p=LOCAL_PROJECTS/pid/entry['file']
    if not p.is_file():p=project_path(pid)/entry['file']
    if not p.is_file():raise HTTPException(404,'Source missing')
    return FileResponse(p,media_type='video/mp4')


def target_file(pid):return project_path(pid)/'target.json'
def read_target(pid):
    p=target_file(pid)
    return json.loads(p.read_text()) if p.is_file() else None
def face_models():
    import cv2, urllib.request
    root=WORK/'face-models';root.mkdir(exist_ok=True)
    models=[('face_detection_yunet_2023mar.onnx','face_detection_yunet'),('face_recognition_sface_2021dec.onnx','face_recognition_sface')]
    for filename,folder in models:
        p=root/filename
        if not p.is_file() or p.stat().st_size<100000:
            tmp=p.with_suffix('.partial')
            url=f'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/{folder}/{filename}'
            with urllib.request.urlopen(url,timeout=60) as response,tmp.open('wb') as out:shutil.copyfileobj(response,out)
            if tmp.stat().st_size<100000:raise RuntimeError('Face model download incomplete')
            tmp.replace(p)
    detector=cv2.FaceDetectorYN.create(str(root/models[0][0]),'',(320,320),0.85,0.3,5000)
    recognizer=cv2.FaceRecognizerSF.create(str(root/models[1][0]),'')
    return detector,recognizer
def detect_faces(im,detector,recognizer):
    import cv2,numpy as np
    h,w=im.shape[:2];scale=min(1.,960/max(h,w))
    small=cv2.resize(im,(max(1,round(w*scale)),max(1,round(h*scale)))) if scale<1 else im
    sh,sw=small.shape[:2];detector.setInputSize((sw,sh))
    _,rows=detector.detect(small);out=[]
    for row in ([] if rows is None else rows):
        x,y,bw,bh=map(float,row[:4])
        if min(bw,bh)<24:continue
        aligned=recognizer.alignCrop(small,row)
        feature=recognizer.feature(aligned).reshape(-1).astype(float)
        norm=np.linalg.norm(feature)
        if norm<1e-8:continue
        out.append({'box':[max(0.,x/sw),max(0.,y/sh),min(1.,(x+bw)/sw),min(1.,(y+bh)/sh)],'feature':(feature/norm).tolist()})
    return out
def pick_match(faces,refs):
    import numpy as np
    ranked=sorted([(max(float(np.dot(f['feature'],ref)) for ref in refs),i) for i,f in enumerate(faces)],reverse=True)
    if not ranked:return None,'absent',None
    score,i=ranked[0]
    if score<.42:return None,'absent',score
    if score<.50 or (len(ranked)>1 and score-ranked[1][0]<.10):return None,'uncertain',score
    return faces[i],'matched',score
def read_frame(cap,f):
    import cv2
    cap.set(cv2.CAP_PROP_POS_FRAMES,int(f));ok,im=cap.read()
    if not ok:raise RuntimeError(f'Cannot decode frame {f}')
    return im

@app.get('/projects/{pid}/target')
def get_target(pid:str):
    require_private()
    t=read_target(pid)
    return {'configured':bool(t),'has_photo':bool(t and t.get('photo')),'id':t.get('id') if t else None}
@app.get('/projects/{pid}/target/photo')
def target_photo(pid:str):
    require_private()
    t=read_target(pid)
    if not t or not t.get('photo'):raise HTTPException(404,'No reference photo')
    name=t['photo']
    if not __import__('re').fullmatch(r'[a-f0-9]{32}\.jpg',name):raise HTTPException(400,'Invalid reference')
    p=project_path(pid)/'target-photos'/name
    if not p.is_file():raise HTTPException(404,'Reference photo missing')
    return FileResponse(p,media_type='image/jpeg')
@app.post('/projects/{pid}/target')
async def choose_target(pid:str,photo:UploadFile=File(...)):
    require_private()
    if not lock.acquire(False):raise HTTPException(409,'Another operation is active')
    try:
        import cv2,numpy as np
        pm=read_project(pid)
        raw=await photo.read(12*1024*1024+1)
        if not raw or len(raw)>12*1024*1024:raise ValueError('Choose a JPG or PNG up to 12 MiB')
        from PIL import Image,ImageOps
        import io
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in ('JPEG','PNG','WEBP'):raise ValueError('Choose a JPG, PNG or WebP photo')
            if image.width*image.height>24000000:raise ValueError('Reference photo is too large; resize it first')
            image=ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((1600,1600))
            im=cv2.cvtColor(np.asarray(image),cv2.COLOR_RGB2BGR)
        detector,recognizer=await __import__('asyncio').to_thread(face_models)
        faces=await __import__('asyncio').to_thread(detect_faces,im,detector,recognizer)
        if len(faces)!=1:raise ValueError('Reference photo must contain exactly one clear detectable face')
        face=faces[0];uid=uuid.uuid4().hex;folder=project_path(pid)/'target-photos';folder.mkdir(exist_ok=True)
        path=folder/(uid+'.jpg')
        if not cv2.imwrite(str(path),im,[cv2.IMWRITE_JPEG_QUALITY,92]):raise IOError('Cannot save reference photo')
        target={'id':uid,'photo':path.name,'box':face['box'],'refs':[face['feature']],'source_sha256':pm['assets']['video']['sha256']}
        previous=read_target(pid)
        saved=read_approvals(pid)
        if saved:
            history=project_path(pid)/'approval-history';history.mkdir(exist_ok=True)
            atomic_json(history/(uuid.uuid4().hex+'.json'),saved)
            atomic_json(approvals_path(pid),{})
        atomic_json(target_file(pid),target)
        shutil.rmtree(project_path(pid)/'thumbnails',ignore_errors=True)
        shutil.rmtree(LOCAL_PROJECTS/pid/'thumbs',ignore_errors=True)
        t=read_timeline(pid)
        if t:
            for z in t['scenes']:
                z.pop('target',None);z.pop('selection_override',None);z.pop('manual_face',None);z.pop('face_preview',None);z.pop('selected_face',None);z['selected']=False
            t.pop('auto_selection_initialized',None)
            save_timeline(pid,t)
        return {'configured':True,'id':uid}
    except Exception as e:raise HTTPException(400,str(e))
    finally:
        try:await photo.close()
        finally:lock.release()
def annotate_target(pid,t,video):
    import cv2
    target=read_target(pid)
    if not target:return t
    if target['source_sha256']!=t['video_sha256']:raise ValueError('Target reference belongs to a different source')
    detector,recognizer=face_models();cap=cv2.VideoCapture(str(video))
    analysis_state.update(stage='Annotating target appearance',done=0,total=len(t['scenes']))
    try:
        for i,x in enumerate(t['scenes']):
            if cancel.is_set():raise InterruptedError('Analysis cancelled')
            a,b=x['start_frame'],x['end_frame'];count=b-a
            frames=sorted(set(a+round((count-1)*j/max(1,min(11,count-1))) for j in range(min(12,count))))
            matches=[];uncertain=0;other=0;missing=0
            for f in frames:
                try:im=read_frame(cap,f)
                except RuntimeError:missing+=1;continue
                faces=detect_faces(im,detector,recognizer);face,label,score=pick_match(faces,target['refs'])
                if face:matches.append({'frame':f,'box':face['box'],'score':round(score,3)});other+=max(0,len(faces)-1)
                elif label=='uncertain':uncertain+=1
            ratio=len(matches)/max(1,len(frames));dur=count*t['video']['fps_den']/t['video']['fps_num']
            label='target' if ratio>=.8 and not uncertain and not missing and .1<=dur<=15 else ('review' if matches or uncertain or missing else 'absent')
            x['target']={'id':target['id'],'label':label,'samples':len(frames),'matches':matches,'ratio':round(ratio,2),'other_faces':other,'uncertain':uncertain}
            # Recommendations do not change manual selections.
            analysis_state.update(done=i+1,total=len(t['scenes']))
    finally:cap.release()
    return t
def face_iou(a,b):
    x,y,r,s=a;u,v,p,q=b
    overlap=max(0,min(r,p)-max(x,u))*max(0,min(s,q)-max(y,v))
    return overlap/max(1e-9,(r-x)*(s-y)+(p-u)*(q-v)-overlap)

def track_motion(previous,current,box):
    """Forward/backward checked sparse optical flow, with conservative affine fit."""
    import cv2,numpy as np
    h,w=previous.shape[:2];x,y,r,s=np.asarray(box)*[w,h,w,h]
    mask=np.zeros((h,w),np.uint8)
    mask[max(0,int(y)):min(h,int(s)),max(0,int(x)):min(w,int(r))]=255
    pts=cv2.goodFeaturesToTrack(previous,80,.015,4,mask=mask)
    if pts is None or len(pts)<6:return None
    opts=dict(winSize=(21,21),maxLevel=3,criteria=(cv2.TERM_CRITERIA_EPS|cv2.TERM_CRITERIA_COUNT,30,.01))
    nxt,ok,_=cv2.calcOpticalFlowPyrLK(previous,current,pts,None,**opts)
    if nxt is None or ok is None:return None
    back,ok2,_=cv2.calcOpticalFlowPyrLK(current,previous,nxt,None,**opts)
    if back is None or ok2 is None:return None
    good=(ok.ravel()>0)&(ok2.ravel()>0)&(np.linalg.norm((back-pts).reshape(-1,2),axis=1)<1.5)
    if good.sum()<6 or good.mean()<.45:return None
    matrix,inliers=cv2.estimateAffinePartial2D(pts.reshape(-1,2)[good],nxt.reshape(-1,2)[good],method=cv2.RANSAC,ransacReprojThreshold=2.5)
    if matrix is None or inliers is None or inliers.mean()<.6:return None
    scale=float(np.hypot(matrix[0,0],matrix[1,0]))
    if not .85<=scale<=1.18:return None
    center=np.array([(x+r)/2,(y+s)/2,1.]);cx,cy=matrix@center
    bw=(r-x)*scale;bh=(s-y)*scale
    out=np.array([cx-bw/2,cy-bh/2,cx+bw/2,cy+bh/2])/[w,h,w,h]
    if min(out)<0 or max(out)>1:return None
    if face_iou(box,out)<.2:return None
    return out.tolist()

def build_target_track(grays,detections,refs,anchor_hint=None,max_gap=8):
    """Identity anchors plus bounded bidirectional flow. Never propagate indefinitely."""
    import numpy as np
    n=len(grays);track=[None]*n;kind=['unresolved']*n
    anchors=[]
    for i,faces in enumerate(detections):
        face,label,score=pick_match(faces,refs)
        if face is not None:anchors.append((i,face['box'],float(score)))
    if not anchors:return track,kind
    # Prefer the user-selected thumbnail's temporal neighborhood, then strongest match.
    seed=min(anchors,key=lambda z:(abs(z[0]-anchor_hint),-z[2])) if anchor_hint is not None else max(anchors,key=lambda z:z[2])
    si,sb,_=seed
    track[si]=sb;kind[si]='identity'
    for direction in (1,-1):
        previous=si;last_anchor=si
        for i in range(si+direction,n if direction>0 else -1,direction):
            if cancel.is_set():raise InterruptedError('Cancelled')
            face,label,score=pick_match(detections[i],refs)
            prediction=track_motion(grays[previous],grays[i],track[previous]) if track[previous] is not None and abs(i-previous)==1 else None
            if face is not None:
                # After short occlusion, strong identity can independently reacquire.
                # A disagreement with local motion is not allowed to paint a different face.
                if prediction is None or face_iou(prediction,face['box'])>=.15:
                    track[i]=face['box'];kind[i]='identity';last_anchor=i
            elif prediction is not None and abs(i-last_anchor)<=max_gap:
                # Never flow through a competing detected face.
                if not any(face_iou(prediction,z['box'])>.25 for z in detections[i]):
                    track[i]=prediction;kind[i]='flow'
            previous=i
    # Fill short gaps only when both sides agree geometrically and no other detected
    # face occupies the interpolated region. Do not extrapolate long missing ranges.
    i=0
    while i<n:
        if track[i] is not None:i+=1;continue
        start=i
        while i<n and track[i] is None:i+=1
        end=i
        if start==0 or end==n or end-start>max_gap:continue
        left,right=np.asarray(track[start-1]),np.asarray(track[end])
        if face_iou(left,right)<.25:continue
        candidates=[]
        for k in range(start,end):
            f=(k-start+1)/(end-start+1);b=((1-f)*left+f*right).tolist()
            if any(face_iou(b,z['box'])>.2 for z in detections[k]):break
            candidates.append(b)
        if len(candidates)==end-start:
            for k,b in enumerate(candidates,start):track[k]=b;kind[k]='interpolated'
    return track,kind

def make_target_crop(pid,sid,source,d):
    import cv2,numpy as np
    target=read_target(pid)
    if not sid:
        if target:raise ValueError('Target configured: choose a timeline scene')
        return source,None
    t=read_timeline(pid);scene=next((x for x in t['scenes'] if x['id']==sid),None)
    if not scene:raise ValueError('Choose an existing timeline scene')
    manual=scene.get('manual_face')
    if not manual and not target:return source,None
    detector,recognizer=face_models()
    refs=target['refs'] if target else []
    anchor_frame=manual['frame'] if manual else scene.get('face_preview',{}).get('frame')
    if manual:
        pm=read_project(pid);original=restore_asset(pid,pm['assets']['video'])
        reference_cap=cv2.VideoCapture(str(original))
        try:im=read_frame(reference_cap,manual['frame'])
        finally:reference_cap.release()
        detected=detect_faces(im,detector,recognizer)
        matches=sorted(((face_iou(manual['box'],z['box']),i,z) for i,z in enumerate(detected)),key=lambda z:z[0],reverse=True)
        if matches and matches[0][0]>=.25 and (len(matches)==1 or matches[0][0]-matches[1][0]>=.1):
            refs=[matches[0][2]['feature']]
        else:
            h,w=im.shape[:2];x1,y1,x2,y2=np.array(manual['box'])*[w,h,w,h]
            dx=(x2-x1)*.35;dy=(y2-y1)*.35
            region=im[max(0,int(y1-dy)):min(h,int(y2+dy)),max(0,int(x1-dx)):min(w,int(x2+dx))]
            found=detect_faces(region,detector,recognizer) if region.size else []
            if len(found)!=1:raise ValueError('Cannot establish a reference from the drawn face; select a clearer thumbnail')
            refs=[found[0]['feature']]
    # Keep only downscaled grayscale motion frames and face detections in RAM.
    # Decode the original aligned sample again for crop generation.
    cap=cv2.VideoCapture(str(source));grays=[];detections=[];h=w=None
    state['stage']='Finding face anchors across the shot'
    try:
        while True:
            if cancel.is_set():raise InterruptedError('Cancelled')
            ok,im=cap.read()
            if not ok:break
            h,w=im.shape[:2];scale=min(1.,640/max(h,w))
            gray=cv2.cvtColor(im,cv2.COLOR_BGR2GRAY)
            grays.append(cv2.resize(gray,(max(1,round(w*scale)),max(1,round(h*scale)))) if scale<1 else gray)
            detections.append(detect_faces(im,detector,recognizer))
            if len(grays)%25==0:log(f'Face analysis: {len(grays)} frames')
    finally:cap.release()
    if not grays:raise ValueError('No decodable target frames')
    fps=t['video']['fps_num']/t['video']['fps_den']
    hint=round((anchor_frame-scene['start_frame'])*25/fps) if anchor_frame is not None else None
    state['stage']='Tracking face forward and backward'
    track,kind=build_target_track(grays,detections,refs,hint)
    del grays
    # Convert normalized face positions to square crop geometry. Unresolved or
    # overlapping faces stay original. Smooth only contiguous accepted frames.
    boxes=[];last=None
    for i,b in enumerate(track):
        if b is None:boxes.append(None);last=None;continue
        smooth=np.asarray(b) if last is None else .75*np.asarray(b)+.25*last
        x1,y1,x2,y2=smooth*[w,h,w,h]
        side=min(max(x2-x1,y2-y1)*1.65,w,h);size=max(2,int(side))
        x=int(max(0,min(w-size,(x1+x2-size)/2)));y=int(max(0,min(h-size,(y1+y2-size)/2)))
        blocked=False
        for other in detections[i]:
            # Only a strong reference match at the expected position is the target.
            similarity=max(float(np.dot(other['feature'],ref)) for ref in refs)
            if similarity>=.50 and face_iou(b,other['box'])>=.35:continue
            ox1,oy1,ox2,oy2=np.asarray(other['box'])*[w,h,w,h]
            if max(x,ox1)<min(x+size,ox2) and max(y,oy1)<min(y+size,oy2):blocked=True;break
        if blocked:
            boxes.append(None);kind[i]='overlap';last=None
        else:boxes.append([x,y,size]);last=smooth
    good=[i for i,b in enumerate(boxes) if b is not None]
    counts={k:kind.count(k) for k in set(kind)}
    log(f'Target tracking: {len(good)}/{len(boxes)} editable frames; {counts}; {len(boxes)-len(good)} kept original')
    if not good:raise ValueError('No reliable non-overlapping target frames found in this shot')
    # Preserve full input length. For unresolved intervals feed nearest valid
    # face crop as a neutral placeholder; NEVER composite those generated frames.
    crop=d/'target-crop.mp4';cap=cv2.VideoCapture(str(source));writer=None
    valid_crops={}
    try:
        for i in good:
            if cancel.is_set():raise InterruptedError('Cancelled')
            # Only boundary crops are needed for filling gaps; cache at most 2 per gap.
            if (i>0 and boxes[i-1] is None) or (i+1<len(boxes) and boxes[i+1] is None):
                im=read_frame(cap,i);x,y,size=boxes[i];valid_crops[i]=cv2.resize(im[y:y+size,x:x+size],(512,512))
        cap.set(cv2.CAP_PROP_POS_FRAMES,0)
        writer=cv2.VideoWriter(str(crop),cv2.VideoWriter_fourcc(*'mp4v'),25,(512,512))
        if not writer.isOpened():raise RuntimeError('Cannot open target crop writer')
        import bisect
        for i,b in enumerate(boxes):
            if cancel.is_set():raise InterruptedError('Cancelled')
            ok,im=cap.read()
            if not ok:raise ValueError('Target crop frame count mismatch')
            if b is None:
                pos=bisect.bisect_left(good,i);near=min(good[max(0,pos-1):min(len(good),pos+1)],key=lambda k:abs(k-i))
                patch=valid_crops[near]
            else:
                x,y,size=b;patch=cv2.resize(im[y:y+size,x:x+size],(512,512))
            writer.write(patch)
    finally:
        cap.release()
        if writer:writer.release()
    atomic_json(d/'target-track.json',{'target_id':target['id'] if target else None,'manual_face':manual,'boxes':boxes,'faces':track,'frame_status':kind,'editable_frames':len(good),'original_frames':len(boxes)-len(good),'fps':25})
    return crop,boxes

def composite_target(source,generated,boxes,dest):
    import cv2,numpy as np
    original=cv2.VideoCapture(str(source));result=cv2.VideoCapture(str(generated));writer=None
    try:
        for i,b in enumerate(boxes):
            if cancel.is_set():raise InterruptedError('Cancelled')
            ok,im=original.read();ok2,gen=result.read()
            if not ok or not ok2:raise ValueError('Target output frame count mismatch')
            if writer is None:
                h,w=im.shape[:2];writer=cv2.VideoWriter(str(dest),cv2.VideoWriter_fourcc(*'mp4v'),25,(w,h))
                if not writer.isOpened():raise RuntimeError('Cannot open target composite writer')
            if b is not None:
                x,y,size=b;patch=cv2.resize(gen,(size,size));roi=im[y:y+size,x:x+size]
                yy,xx=np.mgrid[0:size,0:size];edge=np.minimum(np.minimum(xx,yy),np.minimum(size-1-xx,size-1-yy))
                # Fade modifications near unresolved intervals to avoid abrupt cuts.
                fade=1.
                for k in range(1,4):
                    if (i-k>=0 and boxes[i-k] is None) or (i+k<len(boxes) and boxes[i+k] is None):fade=min(fade,k/4)
                alpha=(np.clip(edge/max(1,size*.12),0,1)*fade).astype(np.float32)[...,None]
                roi[:]=(patch*alpha+roi*(1-alpha)).astype(np.uint8)
            writer.write(im)
        if result.read()[0] or original.read()[0]:raise ValueError('Target output frame count mismatch')
    finally:
        original.release();result.release()
        if writer:writer.release()
    return dest

class TimelineEdit(BaseModel):
    revision:str
    action:str
    scene_id:str
    frame:int|None=None
    selected:bool|None=None
    face_index:int|None=None
    face_box:list[float]|None=None
    preview_key:str|None=None
@app.post('/projects/{pid}/timeline/edit')
def edit_timeline(pid:str,edit:TimelineEdit):
    require_private()
    if not lock.acquire(False): raise HTTPException(409,'Another operation is active')
    try:
        t=read_timeline(pid)
        if not t or t['revision']!=edit.revision: raise HTTPException(409,'Timeline changed; reload')
        scenes=t['scenes'];target=read_target(pid)
        def eligible(scene):
            seconds=(scene['end_frame']-scene['start_frame'])*t['video']['fps_den']/t['video']['fps_num']
            return .1<=seconds<=15
        if edit.action in ('select_all','select_none','select_candidates'):
            for scene in scenes:
                annotation=scene.get('target',{})
                scene['selected']=edit.action=='select_all' or (edit.action=='select_candidates' and ((annotation.get('id')==target['id'] and annotation.get('label')=='target') if target else scene.get('analysis',{}).get('label')=='candidate'))
                if not eligible(scene):scene['selected']=False
                if edit.action=='select_candidates':
                    scene.pop('selection_override',None);scene.pop('manual_face',None)
                else:scene['selection_override']=scene['selected']
                if edit.action=='select_all' and not scene.get('manual_face') and scene.get('face_preview',{}).get('suggested_index') is None:scene['selection_override']=False
            if any(z.get('face_preview') for z in scenes):apply_scene_suggestions(t,target)
            t['auto_selection_initialized']=True
            return save_timeline(pid,t)
        i=next((i for i,x in enumerate(scenes) if x['id']==edit.scene_id),-1)
        if i<0: raise ValueError('Scene not found')
        x=scenes[i];a,b=x['start_frame'],x['end_frame']
        if edit.action=='face_select':
            preview=x.get('face_preview',{})
            if not preview or preview.get('key')!=edit.preview_key:raise ValueError('Preview changed; refresh the scene')
            if edit.selected is False:
                x['selected']=False;x['selection_override']=False;x['selected_face']=None
            else:
                if not eligible(x):raise ValueError('Split this shot into 0.1–15 seconds first')
                if edit.face_index is not None:
                    if not 0<=edit.face_index<len(preview['faces']):raise ValueError('Face not found')
                    box=preview['faces'][edit.face_index]['box']
                else:box=edit.face_box
                if not box or len(box)!=4 or not all(__import__('math').isfinite(v) and 0<=v<=1 for v in box) or box[2]-box[0]<.02 or box[3]-box[1]<.02:raise ValueError('Draw a clear face rectangle')
                new_face={'frame':preview['frame'],'box':box}
                if x.get('manual_face')!=new_face:
                    saved=read_approvals(pid);saved.pop(x['id'],None);atomic_json(approvals_path(pid),saved)
                x['manual_face']=new_face;x['selected']=True;x['selection_override']=True;x['selected_face']=None
        elif edit.action=='select':
            if edit.selected is None: raise ValueError('Missing selection')
            if edit.selected and not eligible(x):raise ValueError('Scene must be 0.1–15 seconds; split long shots first')
            x['selected']=edit.selected;x['selection_override']=bool(edit.selected)
        elif edit.action=='split':
            f=edit.frame
            if f is None or not a<f<b: raise ValueError('Split must be inside scene')
            scenes[i:i+1]=[{'id':uuid.uuid4().hex,'start_frame':a,'end_frame':f,'selected':x['selected']},{'id':uuid.uuid4().hex,'start_frame':f,'end_frame':b,'selected':x['selected']}]
            if 'selection_override' in x:
                for part in scenes[i:i+2]:part['selection_override']=x['selection_override']
        elif edit.action=='boundary':
            if i==len(scenes)-1: raise ValueError('Cannot move final boundary')
            y=scenes[i+1];f=edit.frame
            if f is None or not a<f<y['end_frame']: raise ValueError('Boundary must be inside adjacent pair')
            x['end_frame']=f;y['start_frame']=f
            x['id']=uuid.uuid4().hex;y['id']=uuid.uuid4().hex
            x.pop('analysis',None);y.pop('analysis',None);x.pop('target',None);y.pop('target',None)
            for z in (x,y):
                for key in ('face_preview','manual_face','selected_face','selection_override'):z.pop(key,None)
                z['selected']=False
        elif edit.action=='merge':
            if i==len(scenes)-1: raise ValueError('No next scene')
            y=scenes[i+1]
            scenes[i:i+2]=[{'id':uuid.uuid4().hex,'start_frame':a,'end_frame':y['end_frame'],'selected':x['selected'] or y['selected']}]
            if 'selection_override' in x or 'selection_override' in y:scenes[i]['selection_override']=bool(x['selected'] or y['selected'])
        else: raise ValueError('Unknown action')
        for scene in scenes:
            if not eligible(scene):scene['selected']=False
            if edit.action in ('split','merge','boundary') and not scene.get('face_preview'):scene['selected']=False
        return save_timeline(pid,t)
    except HTTPException: raise
    except Exception as e: raise HTTPException(400,str(e))
    finally: lock.release()
@app.get('/projects/{pid}/thumb/{sid}')
def thumbnail(pid:str,sid:str):
    require_private();t=read_timeline(pid)
    scene=next((x for x in (t or {}).get('scenes',[]) if x['id']==sid),None)
    if not scene: raise HTTPException(404)
    frame=(scene['start_frame']+scene['end_frame']-1)//2
    key=scene.get('face_preview',{}).get('key')
    p=scene_dir(pid)/((key or str(frame))+'.jpg')
    archived=project_path(pid)/'thumbnails'/p.name
    if not p.exists() and archived.is_file():shutil.copyfile(archived,p)
    if not p.exists():
        if not lock.acquire(False): raise HTTPException(409,'Try again when processing stops')
        try:
            video=restore_asset(pid,read_project(pid)['assets']['video'])
            tmp=p.with_name(uuid.uuid4().hex+'.jpg')
            subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(video),'-vf',f'select=eq(n\\,{frame}),scale=320:-2','-frames:v','1',str(tmp)],check=True,timeout=300)
            if not tmp.is_file(): raise ValueError('Thumbnail missing')
            tmp.replace(p)
        finally: lock.release()
    return FileResponse(p,media_type='image/jpeg')


def probe_video(p):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=codec_name,pix_fmt,width,height','-of','json',str(p)],text=True,timeout=30))['streams'][0]
def playback_codec(p):
    info=probe_video(p)
    return ['-c:v','copy'] if info.get('codec_name')=='h264' and info.get('pix_fmt')=='yuv420p' else ['-c:v','libx264','-preset','fast','-crf','17','-pix_fmt','yuv420p']

def process_sample(jid,d,src,aud,project_song,pm,project_id,scene_id,timeline_revision,scene_bounds,start,length,offload,separate,steps,output_audio):
    try:
        state['stage']='Preparing aligned sample'
        v=d/'source.mp4'; a=d/'driving.wav'; mix=d/'mix.wav'; original=d/'original.mp4'
        playback_source=(project_song or src) if output_audio=='original' else aud
        video_seconds=stream_duration(src,'v'); audio_seconds=stream_duration(aud,'a'); mix_seconds=stream_duration(playback_source,'a')
        effective=effective_duration(length,start,video_seconds,audio_seconds,mix_seconds)
        log(f'Requested: {length:.3f}s | Video: {video_seconds:.3f}s | Vocals: {audio_seconds:.3f}s | Effective duration: {effective:.3f}s (25 FPS)')
        state['effective_duration']=effective
        run('ffmpeg','-y','-ss',start,'-i',src,'-t',effective,'-an','-vf','fps=25','-c:v','libx264','-pix_fmt','yuv420p',v)
        # Keep full-quality selected playback audio separate from 16 kHz inference input.
        run('ffmpeg','-y','-ss',start,'-i',playback_source,'-t',effective,'-map','0:a:0','-vn','-c:a','pcm_f32le',mix)
        if separate and (aud==src or (project_id and 'vocals' not in pm['assets'])):
            state['stage']='Separating vocals (Demucs CPU)'
            separation_input=d/'separation-input.wav'
            run('ffmpeg','-y','-ss',start,'-i',aud,'-t',effective,'-vn','-ar','44100','-ac','2',separation_input)
            run(sys.executable,'-u','-m','demucs','--device','cpu','--two-stems','vocals','-o',d/'stems',separation_input)
            stem=d/'stems/htdemucs/separation-input/vocals.wav'
            if not stem.is_file(): raise RuntimeError('Demucs vocals output missing')
            run('ffmpeg','-y','-i',stem,'-ac','1','-ar','16000',a)
        else:
            run('ffmpeg','-y','-ss',start,'-i',aud,'-t',effective,'-vn','-ac','1','-ar','16000',a)
        # Recheck decoded media. Shorten to common complete frames, never pad or stretch.
        actual=min(duration(v),duration(a),duration(mix),effective)
        final_frames=__import__('math').floor(actual*25+1e-7)
        if final_frames<1: raise ValueError('No common complete video frame after decoding')
        effective=final_frames/25
        for p in (v,a,mix):
            if abs(duration(p)-effective)>0.001:
                tmp=p.with_name('trimmed-'+p.name)
                if p==v:
                    run('ffmpeg','-y','-i',p,'-frames:v',final_frames,'-an','-c:v','libx264','-pix_fmt','yuv420p',tmp)
                else:
                    run('ffmpeg','-y','-i',p,'-t',f'{effective:.6f}', '-c:a',('pcm_f32le' if p==mix else 'pcm_s16le'),tmp)
                tmp.replace(p)
        if abs(duration(v)-duration(a))>0.001: raise ValueError('Decoded audio/video alignment failed')
        state['effective_duration']=effective
        log(f'Final common processing duration: {effective:.3f}s; no padding or stretching')
        playback=a if output_audio=='driving' else mix
        log(f'Output audio: {output_audio}; playback source: '+('processed driving vocals' if output_audio=='driving' else ('uploaded target audio' if playback_source!=src else 'source video audio')))
        run('ffmpeg','-y','-i',v,'-i',playback,'-map','0:v','-map','1:a','-c:v','copy','-c:a','aac','-b:a','320k','-movflags','+faststart',original)
        state['files']=['original.mp4']
        state['stage']='Verifying target face in every frame'
        model_video,target_boxes=make_target_crop(project_id,scene_id,v,d) if project_id else (v,None)
        state['stage']='TBDub Student inference'
        out=d/'model-output'; out.mkdir()
        cmd=[PY,'-u','inference.py','--video',model_video,'--audio',a,'--inference-mode','student','--checkpoint-dir',W,'--num-student-steps',steps,'--sigma-shift','1.0','--motion-from-latents','--seed','42','--output-dir',out,'--save-comparison','--preprocess-report',out/'face_detection.json']
        if target_boxes is not None: cmd.append('--cropped-input')
        if offload: cmd.append('--cpu-offload')
        t=time.monotonic(); run(*cmd,cwd=REPO); inference_seconds=time.monotonic()-t
        results=sorted(out.rglob('*.mp4'))
        if not results: raise RuntimeError('No output MP4 generated')
        if target_boxes is not None:
            candidates=[p for p in results if p.stem.endswith('_tbdub')]
            if len(candidates)!=1:raise RuntimeError('Cannot identify target crop output')
            composite=d/'target-full.mp4';composite_target(v,candidates[0],target_boxes,composite);results=[composite]
        state['stage']='Muxing results with selected output audio'
        for i,f in enumerate(results):
            name=f'result_{i+1:02d}_{f.stem}.mp4'
            # Do not silently hide duration errors: results remain available with a warning.
            delta=abs(duration(f)-duration(v))
            if delta>0.08: log(f'WARNING: {f.name} differs in duration by {delta:.3f}s; review before use.')
            run('ffmpeg','-y','-i',f,'-i',playback,'-map','0:v:0','-map','1:a:0',*playback_codec(f),'-c:a','aac','-b:a','320k','-movflags','+faststart',d/name)
            state['files'].append(name)
        state['stage']='Saving verified results to archive'
        dest=ROOT/'results'/jid; dest.mkdir(parents=True,exist_ok=False)
        for name in state['files']: copy_checked(d/name,dest/name)
        copy_checked(d/'job.log',dest/'job.log')
        if (d/'target-track.json').is_file():copy_checked(d/'target-track.json',dest/'target-track.json')
        report=out/'face_detection.json'
        if report.is_file(): copy_checked(report,dest/report.name)
        record={'target_id':json.loads((d/'target-track.json').read_text())['target_id'] if (d/'target-track.json').is_file() else None,'manual_face':json.loads((d/'target-track.json').read_text()).get('manual_face') if (d/'target-track.json').is_file() else None,'scene_bounds':scene_bounds,'scene_id':scene_id or None,'timeline_revision':timeline_revision or None,'project_id':project_id or None,'created':time.time(),'start':start,'requested_duration':length,'duration':effective,'steps':steps,'cpu_offload':offload,'inference_seconds':inference_seconds,'input_sha256':sha(v),'driving_sha256':sha(a),'output_audio':output_audio,'playback_sha256':sha(playback),'outputs':{name:sha(dest/name) for name in state['files']}}
        tmp=dest/'complete.partial'; tmp.write_text(json.dumps(record,indent=2)); tmp.replace(dest/'complete.json')
        state['archive_path']=str(dest)
        state['file_sizes']={name:(d/name).stat().st_size for name in state['files']}
        log(f'Inference: {inference_seconds:.1f}s | Saved: {dest}')
        state.update(status='complete',stage='Review results')
        return record
    except InterruptedError as e:
        log(str(e)); state.update(status='cancelled',stage='Cancelled'); raise
    except Exception as e:
        log(repr(e)); state.update(status='failed',stage='Error; see live log'); raise
    finally:
        state['elapsed']=time.monotonic()-state['started']


@app.post('/start')
async def start(video:UploadFile|None=File(None),vocals:UploadFile|None=File(None),video_path:str=Form(''),vocals_path:str=Form(''),start:float=Form(0),length:float=Form(6),offload:bool=Form(True),separate:bool=Form(True),steps:int=Form(2),output_audio:str=Form('target'),project_id:str=Form(''),scene_id:str=Form(''),timeline_revision:str=Form('')):
    if scene_id and not project_id: raise HTTPException(400,'Scene requires a project')
    if not (__import__('math').isfinite(start) and __import__('math').isfinite(length) and 0<=start and 0<length<=15 and steps in (2,4,8)): raise HTTPException(400,'Invalid start, duration or steps')
    if output_audio not in ('target','original','driving'): raise HTTPException(400,'Invalid output audio selection')
    if not lock.acquire(False): raise HTTPException(409,'Another job is active')
    cancel.clear()
    jid=uuid.uuid4().hex; d=JOBS/jid
    try: d.mkdir()
    except Exception:
        lock.release();raise
    if not password: public_jobs.add(jid)
    state.update(status='running',stage='Receiving inputs',job_id=jid,started=time.monotonic(),elapsed=0,logs=[],files=[],effective_duration=None,archive_path=None,file_sizes={})
    try:
        project_song=None
        if project_id:
            require_private(); pm=read_project(project_id)
            if scene_id:
                tl=read_timeline(project_id)
                if not tl or tl['revision']!=timeline_revision: raise ValueError('Timeline changed; reload scene')
                scene=next((x for x in tl['scenes'] if x['id']==scene_id),None)
                if not scene: raise ValueError('Scene no longer exists')
                rate=tl['video']['fps_den']/tl['video']['fps_num']
                start=scene['start_frame']*rate; length=(scene['end_frame']-scene['start_frame'])*rate
                if length>15 or length<0.1: raise ValueError('Split scene into intervals between 0.1 and 15 seconds')
            src=restore_asset(project_id,pm['assets']['video'])
            project_song=restore_asset(project_id,pm['assets']['song']) if 'song' in pm['assets'] else src
        elif video and video.filename:
            src=d/'uploaded-video'; await upload_to(video,src)
        elif video_path.strip():
            src=safe_drive(video_path.strip())
        else: raise ValueError('Upload a video or specify a Drive path')
        if project_id:
            aud=restore_asset(project_id,pm['assets']['vocals']) if 'vocals' in pm['assets'] else project_song
        elif vocals and vocals.filename:
            aud=d/'uploaded-vocals'; await upload_to(vocals,aud)
        elif vocals_path.strip(): aud=safe_drive(vocals_path.strip())
        else: aud=src
    except Exception as e:
        state.update(status='failed',stage='Input error')
        try: log(str(e))
        finally: lock.release()
        raise HTTPException(400,str(e))
    def worker():
        try:
            process_sample(jid,d,src,aud,project_song,pm if project_id else {},project_id,scene_id,timeline_revision,{'start_frame':scene['start_frame'],'end_frame':scene['end_frame']} if project_id and scene_id else None,start,length,offload,separate,steps,output_audio)
        except Exception:
            pass # process_sample has already logged the failure.
        finally:
            lock.release()
    threading.Thread(target=worker,daemon=True).start()
    return {'job_id':jid}

# One sequential GPU worker. Queue snapshots live on Drive; no background promise across VM shutdown.
batch_state={'active':False,'project_id':None,'queue_id':None,'items':[]}
def queue_path(pid):
    return project_path(pid)/'queue.json'
def read_queue(pid):
    p=queue_path(pid)
    if not p.is_file(): return None
    q=json.loads(p.read_text())
    # Recover interrupted state only while holding the global operation lock.
    return q
def save_queue(pid,q):
    atomic_json(queue_path(pid),q)
def reusable_results(pid,tl,needed):
    reference=read_target(pid);target_id=reference['id'] if reference else None
    scenes={x['id']:x for x in tl['scenes'] if x['id'] in needed}
    if not scenes:return {}
    candidates={}
    for p in (ROOT/'results').glob('*/complete.json'):
        try:
            m=json.loads(p.read_text())
            x=scenes.get(m.get('scene_id'))
            if not x or m.get('project_id')!=pid or m.get('target_id')!=target_id or m.get('manual_face')!=x.get('manual_face'):continue
            if m.get('scene_bounds')!={k:x[k] for k in ('start_frame','end_frame')}:continue
            candidates.setdefault(x['id'],[]).append((m.get('created',0),p.parent.name,m))
        except (OSError,ValueError,TypeError):continue
    reusable={};approvals_saved=read_approvals(pid)
    for sid,records in candidates.items():
        # Prefer an already approved result, then the newest verified result.
        approved=approvals_saved.get(sid,{})
        records.sort(key=lambda z:(z[1]==approved.get('job_id'),z[0]),reverse=True)
        for _,jid,m in records:
            for name in m.get('outputs',{}):
                if not name.startswith('result_') or 'compar' in name.lower():continue
                try:
                    check_candidate(pid,tl,scenes[sid],jid,name)
                    reusable[sid]=jid
                    break
                except Exception:continue
            if sid in reusable:break
    return reusable

def recover_queue(pid,q):
    if not q: return q
    changed=False
    for item in q['items']:
        if item['status']=='processing':
            jid=item.get('job_id')
            p=ROOT/'results'/jid/'complete.json' if jid else None
            if p and p.is_file():
                try:
                    m=json.loads(p.read_text())
                    if m.get('project_id')==pid and m.get('scene_id')==item['scene_id'] and m.get('scene_bounds')==item['bounds'] and m.get('manual_face')==item.get('manual_face') and m.get('target_id')==q.get('target_id') and any(name.startswith('result_') and 'compar' not in name.lower() for name in m['outputs']) and all(sha(p.parent/name)==digest for name,digest in m['outputs'].items()):
                        item['status']='complete';changed=True;continue
                except Exception: pass
            item['status']='interrupted';changed=True
    if changed: save_queue(pid,q)
    return q
@app.get('/projects/{pid}/queue')
def get_queue(pid:str):
    require_private()
    q=read_queue(pid)
    if lock.acquire(False):
        try: q=recover_queue(pid,q)
        finally: lock.release()
    return {'queue':q,'active':batch_state['active'] and batch_state['project_id']==pid}
class QueueRequest(BaseModel):
    revision:str
    steps:int=2
    offload:bool=True
    separate:bool=True
    output_audio:str='original'
    mode:str='selected'
    scene_id:str|None=None
@app.post('/projects/{pid}/queue/start')
def start_queue(pid:str,req:QueueRequest):
    require_private()
    if req.steps not in (2,4,8) or req.output_audio not in ('target','original','driving') or req.mode not in ('selected','resume','scene'): raise HTTPException(400,'Invalid queue settings')
    if not lock.acquire(False): raise HTTPException(409,'Another operation is active')
    try:
        pm=read_project(pid);tl=read_timeline(pid)
        if not tl or req.revision!=tl['revision']: raise ValueError('Timeline changed; reload')
        old=recover_queue(pid,read_queue(pid))
        rate=tl['video']['fps_den']/tl['video']['fps_num']
        scenes={x['id']:x for x in tl['scenes']}
        if req.mode=='resume':
            if not old: raise ValueError('No saved queue to resume')
            q=old
            for item in q['items']:
                if item['status'] in ('pending','failed','cancelled','interrupted'):
                    scene=scenes.get(item['scene_id'])
                    if not scene or any(scene[k]!=item['bounds'][k] for k in ('start_frame','end_frame')):
                        raise ValueError('Scene boundaries changed; create a new queue')
                    if item.get('manual_face')!=scene.get('manual_face'):raise ValueError('Selected face changed; start a new queue')
                    if not scene.get('selected'):
                        item['status']='cancelled';continue
                    item['status']='pending';item['error']=None
            q['revision']=tl['revision']
        else:
            chosen=[x for x in tl['scenes'] if (x['id']==req.scene_id if req.mode=='scene' else x['selected'])]
            if not chosen: raise ValueError('Select at least one scene')
            items=[]
            for x in chosen:
                if x.get('face_preview') and not x.get('selected'):raise ValueError('Select a face in this scene first')
                seconds=(x['end_frame']-x['start_frame'])*rate
                if not 0.1<=seconds<=15: raise ValueError('Split selected scenes to intervals of 0.1–15 seconds')
                items.append({'scene_id':x['id'],'bounds':{k:x[k] for k in ('start_frame','end_frame')},'manual_face':x.get('manual_face'),'status':'pending','job_id':None,'error':None})
            q={'id':uuid.uuid4().hex,'project_id':pid,'revision':tl['revision'],'created':time.time(),'settings':{'steps':req.steps,'offload':req.offload,'separate':req.separate,'output_audio':req.output_audio},'items':items}
        target=read_target(pid);target_id=target['id'] if target else None
        if req.mode=='resume' and q.get('target_id')!=target_id:raise ValueError('Reference changed; start a new queue')
        q['target_id']=target_id
        # Manual scene choices are allowed regardless of sampled recommendations.
        # make_target_crop performs the strict per-frame reference check before inference.
        # Reconcile both new queues and accidentally restarted older queues
        # against all durable results, including archived queue history.
        reused=0
        if req.mode!='scene':
            state.update(status='running',stage='Checking previously saved scene results',started=time.monotonic(),elapsed=0)
            available=reusable_results(pid,tl,{x['scene_id'] for x in q['items'] if x['status']=='pending'})
            for item in q['items']:
                if item['status']!='pending':continue
                jid=available.get(item['scene_id'])
                if jid:
                    item.update(status='complete',job_id=jid,error=None,reused=True)
                    reused+=1
        pending=sum(x['status']=='pending' for x in q['items'])
        if old and req.mode!='resume':
            history=project_path(pid)/'queue-history';history.mkdir(exist_ok=True)
            atomic_json(history/(old['id']+'.json'),old)
        save_queue(pid,q)
        if not pending:
            state.update(status='complete',stage='All selected scenes already saved; nothing to process',job_id=None,files=[],archive_path=None,elapsed=0)
            lock.release()
            return {'queue_id':q['id'],'count':len(q['items']),'pending':0,'reused':reused}
        cancel.clear()
        batch_state.update(active=True,project_id=pid,queue_id=q['id'],items=q['items'])
        state.update(status='running',stage='Restoring project assets',job_id=None,started=time.monotonic(),elapsed=0,logs=[],files=[],effective_duration=None)
    except Exception as e:
        state.update(status='failed',stage='Queue planning failed: '+str(e))
        lock.release();raise HTTPException(400,str(e))
    def batch_worker():
        try:
            src=restore_asset(pid,pm['assets']['video'])
            song=restore_asset(pid,pm['assets']['song']) if 'song' in pm['assets'] else src
            aud=restore_asset(pid,pm['assets']['vocals']) if 'vocals' in pm['assets'] else song
            for item in q['items']:
                if cancel.is_set(): break
                if item['status']!='pending': continue
                jid=uuid.uuid4().hex;d=JOBS/jid;d.mkdir()
                item.update(status='processing',job_id=jid,error=None);save_queue(pid,q)
                state.update(status='running',stage='Starting queued scene',job_id=jid,started=time.monotonic(),elapsed=0,logs=[],files=[],effective_duration=None)
                bounds=item['bounds']
                try:
                    process_sample(jid,d,src,aud,song,pm,pid,item['scene_id'],q['revision'],bounds,bounds['start_frame']*rate,(bounds['end_frame']-bounds['start_frame'])*rate,**q['settings'])
                    item['status']='complete'
                except InterruptedError as e:
                    item.update(status='cancelled',error=str(e))
                except Exception as e:
                    item.update(status='failed',error=str(e))
                save_queue(pid,q)
            state.update(status='cancelled' if cancel.is_set() else 'complete',stage='Queue stopped; pending scenes saved' if cancel.is_set() else 'Queue finished; inspect per-scene results')
        except Exception as e:
            log(repr(e));state.update(status='failed',stage='Queue failed; resume saved queue')
        finally:
            batch_state.update(active=False)
            lock.release()
    threading.Thread(target=batch_worker,daemon=True).start()
    return {'queue_id':q['id'],'count':len(q['items']),'pending':pending,'reused':reused}


def approvals_path(pid): return project_path(pid)/'approvals.json'
def read_approvals(pid):
    p=approvals_path(pid)
    return json.loads(p.read_text()) if p.is_file() else {}
def result_record(pid,jid,name):
    if not __import__('re').fullmatch('[a-f0-9]{32}',jid) or Path(name).name!=name or not name.startswith('result_') or not name.endswith('.mp4'): raise ValueError('Invalid result')
    p=ROOT/'results'/jid
    m=json.loads((p/'complete.json').read_text())
    if m.get('project_id')!=pid or name not in m['outputs']: raise ValueError('Result does not belong to project')
    if sha(p/name)!=m['outputs'][name]: raise ValueError('Result integrity mismatch')
    return m,p/name
def check_candidate(pid,t,scene,jid,name):
    m,p=result_record(pid,jid,name)
    bounds={k:scene[k] for k in ('start_frame','end_frame')}
    reference=read_target(pid)
    if m.get('target_id')!=(reference['id'] if reference else None):raise ValueError('Result belongs to a different target reference; process this scene again')
    if m.get('manual_face')!=scene.get('manual_face'):raise ValueError('Selected face changed; process this scene again')
    if m.get('scene_id')!=scene['id'] or m.get('scene_bounds')!=bounds: raise ValueError('Result is stale or not linked to this scene')
    if 'comparison' in name.lower() or 'compare' in name.lower(): raise ValueError('Comparison videos cannot replace a scene')
    info=video_info(p);v=t['video']
    if (info['width'],info['height'])!=(v['width'],v['height']): raise ValueError('Result resolution differs from source; select the full-frame output')
    target=(bounds['end_frame']-bounds['start_frame'])*v['fps_den']/v['fps_num']
    actual=info['frames']*info['fps_den']/info['fps_num']
    if abs(actual-target)>max(1/25,v['fps_den']/v['fps_num'])+1e-5: raise ValueError('Result does not cover the full scene')
    return m,p,info
def effective_approvals(pid,t,verify=False):
    if not t:return {}
    reference=read_target(pid);target_id=reference['id'] if reference else None
    scenes={x['id']:x for x in t['scenes'] if x.get('selected')}
    saved=read_approvals(pid);chosen={};original=set()
    def valid_meta(m,x):
        return (m.get('target_id')==target_id and m.get('manual_face')==x.get('manual_face')
                and m.get('bounds',m.get('scene_bounds'))=={k:x[k] for k in ('start_frame','end_frame')})
    for sid,x in scenes.items():
        m=saved.get(sid,{})
        if not valid_meta(m,x):continue
        if m.get('use_original'):
            original.add(sid);continue
        if m.get('job_id') and m.get('name'):
            chosen[sid]=dict(m,automatic=False)
    needed=set(scenes)-set(chosen)-original
    if not needed:return chosen
    candidates={}
    for p in (ROOT/'results').glob('*/complete.json'):
        try:
            m=json.loads(p.read_text());sid=m.get('scene_id')
            if sid not in needed or m.get('project_id')!=pid or not valid_meta(m,scenes[sid]):continue
            for name,digest in m.get('outputs',{}).items():
                if Path(name).name!=name or not name.startswith('result_') or not name.endswith('.mp4') or 'compar' in name.lower():continue
                if not (p.parent/name).is_file():continue
                candidates.setdefault(sid,[]).append((m.get('created',0),p.parent.name,name,digest,m))
        except (OSError,ValueError,TypeError):continue
    for sid,records in candidates.items():
        for _,jid,name,digest,m in sorted(records,key=lambda z:z[0],reverse=True):
            if verify:
                if cancel.is_set():raise InterruptedError('Export cancelled')
                try:check_candidate(pid,t,scenes[sid],jid,name)
                except Exception as e:
                    log(f'Skipping unusable saved result {jid}/{name}: {e}')
                    continue
            chosen[sid]={'target_id':target_id,'manual_face':m.get('manual_face'),'job_id':jid,'name':name,'bounds':m['scene_bounds'],'sha256':digest,'automatic':True}
            break
    return chosen

def original_overrides(pid,t):
    reference=read_target(pid);target_id=reference['id'] if reference else None
    saved=read_approvals(pid)
    return {x['id'] for x in t['scenes'] if x.get('selected') and saved.get(x['id'],{}).get('use_original') and saved[x['id']].get('target_id')==target_id and saved[x['id']].get('manual_face')==x.get('manual_face') and saved[x['id']].get('bounds')=={k:x[k] for k in ('start_frame','end_frame')}}

class Approval(BaseModel):
    revision:str
    scene_id:str
    job_id:str|None=None
    name:str|None=None
    automatic:bool=False
@app.get('/projects/{pid}/approvals')
def approvals(pid:str):
    require_private()
    t=read_timeline(pid)
    return effective_approvals(pid,t)
@app.post('/projects/{pid}/approve')
def approve(pid:str,req:Approval):
    require_private()
    if not lock.acquire(False): raise HTTPException(409,'Another operation is active')
    try:
        t=read_timeline(pid)
        if not t or t['revision']!=req.revision: raise ValueError('Timeline changed; reload')
        x=next((x for x in t['scenes'] if x['id']==req.scene_id),None)
        if not x: raise ValueError('Unknown scene')
        saved=read_approvals(pid)
        if req.automatic:
            saved.pop(x['id'],None)
        elif req.job_id is None:
            reference=read_target(pid)
            saved[x['id']]={'use_original':True,'target_id':reference['id'] if reference else None,'manual_face':x.get('manual_face'),'bounds':{k:x[k] for k in ('start_frame','end_frame')}}
        else:
            m,p,info=check_candidate(pid,t,x,req.job_id,req.name or '')
            saved[x['id']]={'target_id':m.get('target_id'),'manual_face':m.get('manual_face'),'job_id':req.job_id,'name':req.name,'bounds':{k:x[k] for k in ('start_frame','end_frame')},'sha256':m['outputs'][req.name]}
        atomic_json(approvals_path(pid),saved)
        return saved
    except Exception as e: raise HTTPException(400,str(e))
    finally: lock.release()
export_state={'status':'idle','project_id':None,'id':None,'stage':'Ready','done':0,'total':0,'error':None}
def export_index(pid):
    root=project_path(pid)/'exports'
    items=[]
    for p in root.glob('*/complete.json'):
        try: items.append(json.loads(p.read_text()))
        except Exception: continue
    return sorted(items,key=lambda x:x['created'],reverse=True)
@app.get('/projects/{pid}/exports')
def exports(pid:str):
    require_private()
    return {'state':dict(export_state) if export_state['project_id']==pid else {'status':'idle'},'files':export_index(pid)}
@app.get('/projects/{pid}/exports/{eid}')
def download_export(pid:str,eid:str,delivery:bool=False,preview:bool=False):
    require_private()
    if not __import__('re').fullmatch('[a-f0-9]{32}',eid): raise HTTPException(404)
    p=project_path(pid)/'exports'/eid
    if not (p/'complete.json').is_file(): raise HTTPException(404)
    name='delivery.mp4' if delivery else 'master.mkv'
    local=LOCAL_PROJECTS/pid/'exports'/eid/name
    f=local if local.is_file() else p/name
    if not f.is_file(): raise HTTPException(404)
    return FileResponse(f,media_type='video/mp4' if delivery else 'video/x-matroska',filename=None if preview else name)

def decoded_audio_duration(p):
    # Container duration cannot prove that the audio stream itself reaches the end.
    info=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','a:0','-show_entries','stream=sample_rate:frame=nb_samples','-of','json',str(p)],text=True,timeout=600))
    rate=int(info['streams'][0]['sample_rate'])
    return sum(int(x.get('nb_samples',0)) for x in info.get('frames',[]))/rate
def frame_hashes(p):
    data=subprocess.check_output(['ffmpeg','-hide_banner','-loglevel','error','-i',str(p),'-map','0:v:0','-f','framemd5','-'],text=True,timeout=1800)
    return [line.rsplit(',',1)[1].strip() for line in data.splitlines() if line and not line.startswith('#')]
def verify_original_frames(source,master,t,approved_ids):
    before,after=frame_hashes(source),frame_hashes(master)
    if len(before)!=t['video']['frames'] or len(after)!=len(before): raise ValueError('Decoded frame count differs')
    count=0
    for x in t['scenes']:
        if x['id'] in approved_ids: continue
        a,b=x['start_frame'],x['end_frame']
        if before[a:b]!=after[a:b]: raise ValueError(f'Untouched frames differ at scene {x["id"]}')
        count+=b-a
    return count

class ExportRequest(BaseModel):
    revision:str
    allow_unapproved:bool=True
    delivery_mp4:bool=True
@app.post('/projects/{pid}/export')
def export_project(pid:str,req:ExportRequest):
    require_private()
    if not lock.acquire(False): raise HTTPException(409,'Another operation is active')
    try:
        t=read_timeline(pid);pm=read_project(pid)
        if not t or t['revision']!=req.revision: raise ValueError('Timeline changed; reload')
        # Automatic result resolution happens inside the export worker.
        eid=uuid.uuid4().hex;work=LOCAL_PROJECTS/pid/'exports'/eid;work.mkdir(parents=True)
        cancel.clear()
        export_state.update(status='running',project_id=pid,id=eid,stage='Preparing source',done=0,total=len(t['scenes']),error=None)
        state.update(status='running',stage='Exporting lossless master',job_id=None,started=time.monotonic(),elapsed=0,logs=[],files=[],effective_duration=None)
    except Exception as e:
        lock.release();raise HTTPException(400,str(e))
    def export_worker():
        try:
            export_state['stage']='Selecting saved results automatically'
            approved=effective_approvals(pid,t,verify=True)
            original=original_overrides(pid,t)
            missing=[x['id'] for x in t['scenes'] if x['selected'] and x['id'] not in approved and x['id'] not in original]
            if missing and not req.allow_unapproved:raise ValueError(f'{len(missing)} selected scenes have no usable result. Enable original fallback or process unfinished scenes.')
            log(f'Export: {len(approved)} saved results selected; {len(missing)} unfinished scenes use original; {len(original)} explicit original overrides')
            src=restore_asset(pid,pm['assets']['video'])
            song=restore_asset(pid,pm['assets']['song']) if 'song' in pm['assets'] else src
            v=t['video'];fps=f"{v['fps_num']}/{v['fps_den']}";total=v['frames']*v['fps_den']/v['fps_num']
            export_state['stage']='Checking master audio duration'
            audio_seconds=decoded_audio_duration(song)
            if not __import__('math').isfinite(audio_seconds) or audio_seconds<=0:raise ValueError('Master audio is empty or invalid')
            audio_padding=max(0.,total-audio_seconds)
            audio_trim=max(0.,audio_seconds-total)
            log(f'Master audio: {audio_seconds:.6f}s | Video: {total:.6f}s | End silence: {audio_padding:.6f}s | End trim: {audio_trim:.6f}s')
            if audio_padding>0.001:log('Master audio is shorter than video. Adding silence only at the end; no time stretching or video trimming.')
            if audio_trim>0.001:log('Master audio is longer than video. Trimming only the excess audio at the end.')
            # Keep source pixel format where FFV1 supports it. Reject color-format changes in final verification.
            meta=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=pix_fmt,color_range,color_space,color_transfer,color_primaries','-of','json',str(src)],text=True))['streams'][0]
            pix=meta['pix_fmt']
            color=[]
            for key,flag in [('color_range','-color_range'),('color_space','-colorspace'),('color_transfer','-color_trc'),('color_primaries','-color_primaries')]:
                if meta.get(key) not in (None,'unknown','unspecified'): color += [flag,meta[key]]
            segments=[]; used=[]
            for i,x in enumerate(t['scenes']):
                if cancel.is_set(): raise InterruptedError('Export cancelled')
                a,b=x['start_frame'],x['end_frame'];count=b-a
                export_state['stage']=f'Rendering scene {i+1}/{len(t["scenes"])}'
                p=work/f'scene-{i:06d}.mkv'
                chosen=approved.get(x['id'])
                if chosen:
                    m,f,info=check_candidate(pid,t,x,chosen['job_id'],chosen['name'])
                    if m['outputs'][chosen['name']]!=chosen['sha256']: raise ValueError('Approval checksum changed')
                    # Only timestamp-based rate conversion and at most one frame of tail fill.
                    vf=f'fps={fps},tpad=stop_mode=clone:stop_duration={v["fps_den"]/v["fps_num"]},trim=end_frame={count},setpts=N/({fps}*TB)'
                    inp=f
                    used.append({'scene_id':x['id'],'job_id':chosen['job_id'],'name':chosen['name'],'automatic':chosen.get('automatic',False)})
                else:
                    inp=src;vf=f'trim=start_frame={a}:end_frame={b},setpts=N/({fps}*TB)'
                # N/(num/den*TB) uses rational source FPS; explicit output rate retains CFR.
                run('ffmpeg','-hide_banner','-loglevel','warning','-y','-i',inp,'-map','0:v:0','-an','-vf',vf,'-frames:v',count,'-r',fps,'-c:v','ffv1','-level','3','-pix_fmt',pix,*color,p)
                got=video_info(p)
                if got['frames']!=count or (got['width'],got['height'])!=(v['width'],v['height']): raise ValueError(f'Scene {i+1} frame validation failed')
                segments.append(p);export_state['done']=i+1
            # Decode concatenated lossless segments then assign one continuous frame clock.
            manifest=work/'concat.txt'
            manifest.write_text(''.join(f"file '{p.name}'\n" for p in segments))
            master=work/'master.mkv'
            export_state['stage']='Muxing continuous master song'
            run('ffmpeg','-hide_banner','-loglevel','warning','-y','-f','concat','-safe','1','-i',manifest,'-i',song,'-map','0:v:0','-map','1:a:0','-vf',f'setpts=N/({fps}*TB)','-r',fps,'-c:v','ffv1','-level','3','-pix_fmt',pix,*color,'-af',f'asetpts=PTS-STARTPTS,apad,atrim=duration={total:.9f},asetpts=PTS-STARTPTS','-c:a','flac',master)
            got=video_info(master)
            if any(got[k]!=v[k] for k in ('frames','width','height','fps_num','fps_den')): raise ValueError('Final master frame count, dimensions or FPS mismatch')
            if abs(decoded_audio_duration(master)-total)>0.05: raise ValueError('Final master audio duration mismatch')
            if probe_video(master)['pix_fmt']!=pix: raise ValueError('Master pixel format changed')
            export_state['stage']='Verifying untouched frame hashes'
            unchanged=verify_original_frames(src,master,t,{x['scene_id'] for x in used})
            dest=project_path(pid)/'exports'/eid;dest.mkdir(parents=True)
            copy_checked(master,dest/'master.mkv')
            record={'id':eid,'created':time.time(),'revision':t['revision'],'frames':v['frames'],'fps':fps,'duration':total,'source_audio_duration':audio_seconds,'audio_end_padding_seconds':audio_padding,'audio_end_trim_seconds':audio_trim,'width':v['width'],'height':v['height'],'bytes':master.stat().st_size,'sha256':sha(master),'approved':used,'missing_processed_scenes':missing,'explicit_original_scenes':sorted(original),'original_scenes':len(t['scenes'])-len(used),'verified_original_frames':unchanged,'format':'FFV1 + FLAC / Matroska'}
            if req.delivery_mp4:
                export_state['stage']='Encoding publishing MP4'
                delivery=work/'delivery.mp4'
                run('ffmpeg','-hide_banner','-loglevel','warning','-y','-i',master,'-map','0:v:0','-map','0:a:0','-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-b:a','320k','-movflags','+faststart',delivery)
                check=video_info(delivery)
                if any(check[k]!=v[k] for k in ('frames','width','height','fps_num','fps_den')): raise ValueError('Delivery MP4 frame validation failed')
                if abs(decoded_audio_duration(delivery)-total)>0.05: raise ValueError('Delivery audio duration mismatch')
                copy_checked(delivery,dest/'delivery.mp4')
                record['delivery']={'bytes':delivery.stat().st_size,'sha256':sha(delivery)}
            atomic_json(dest/'complete.json',record)
            for p in segments:p.unlink(missing_ok=True)
            export_state.update(status='complete',stage='Verified master saved')
            state.update(status='complete',stage='Verified master saved')
        except InterruptedError as e:
            export_state.update(status='cancelled',error=str(e));state.update(status='cancelled',stage='Export cancelled')
        except Exception as e:
            log(repr(e));export_state.update(status='failed',error=str(e));state.update(status='failed',stage='Export failed')
        finally:
            state['elapsed']=time.monotonic()-state['started'];lock.release()
    threading.Thread(target=export_worker,daemon=True).start()
    return {'id':eid}

@app.post('/cancel')
def stop():
    cancel.set(); return {'requested':True}
@app.get('/status')
def status():
    s=dict(state); s['logs']=list(state['logs']);
    runtime_log=WORK/'runtime.log'
    if runtime_log.is_file():
        with runtime_log.open('rb') as f:
            f.seek(max(0,runtime_log.stat().st_size-24000)); setup=f.read().decode(errors='replace').splitlines()[-100:]
        s['logs']=setup+['--- Studio job console ---']+s['logs']
    s['files']=list(state['files'])
    if s.get('job_id'):
        s['file_sizes']={name:(JOBS/s['job_id']/name).stat().st_size for name in s['files'] if (JOBS/s['job_id']/name).is_file()}
    if not password: s.pop('archive_path',None)
    s['batch_active']=batch_state['active']
    s['batch_project_id']=batch_state['project_id']
    if s['status']=='running': s['elapsed']=time.monotonic()-s['started']
    try: s['gpu']=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.used,memory.total,utilization.gpu','--format=csv,noheader'],text=True,timeout=3).strip()
    except Exception: s['gpu']='GPU telemetry unavailable'
    return s
@app.get('/media/{jid}/{name}')
def media(jid:str,name:str,download:bool=False):
    if not __import__('re').fullmatch('[a-f0-9]{32}',jid) or Path(name).name!=name or not name.endswith('.mp4'): raise HTTPException(404)
    if not password and jid not in public_jobs: raise HTTPException(404)
    p=JOBS/jid/name
    if not p.is_file() and password: p=ROOT/'results'/jid/name
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p,media_type='video/mp4',filename=name if download else None)
@app.get('/')
def home(): return HTMLResponse(HTML)
HTML=r"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>TBDub Studio</title><style>
*{box-sizing:border-box}body{font:15px system-ui;background:#111722;color:#e4ebf6;margin:0}main{max-width:1180px;margin:32px auto;padding:0 20px}section{background:#1b2433;border:1px solid #354258;border-radius:12px;padding:20px;margin:16px 0}h1{font-size:29px}h2{font-size:18px}label{display:block;margin:10px 0}input,select,button{padding:9px;background:#101722;color:#e4ebf6;border:1px solid #52617b;border-radius:6px}input[type=text]{width:100%}button{background:#315c9b;cursor:pointer}button:disabled{opacity:.5}pre{height:300px;overflow:auto;background:#0b1019;padding:14px;white-space:pre-wrap;overflow-wrap:anywhere}video{width:100%;max-height:420px;background:#000}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px}a{color:#a7c7ff}small{color:#b6c4d8}progress{width:100%}

.toolbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:12px 0}.toolbar label{margin:0}.scene-card{border:1px solid #354258;background:#141d2a;border-radius:10px;overflow:hidden;padding:0;min-width:0}.scene-card.selected{border:2px solid #6bd69b}.scene-card .body{padding:10px}.scene-card h3{margin:0 0 6px;font-size:15px}.scene-card img{width:100%;aspect-ratio:16/9;object-fit:contain;display:block;background:#0b1019;cursor:pointer}.scene-card .badge{font-size:12px;color:#b6c4d8}.scene-card label{margin:8px 0}.scene-card details{font-size:12px;margin-top:8px}.scene-card button{font-size:12px;padding:6px;margin:3px}.scene-card summary,summary{cursor:pointer;color:#a7c7ff}#scenes{grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:10px;margin-top:12px}#sceneplayer{max-width:760px;margin:12px auto}#runqueue{background:#187b50;font-weight:bold}#timelinebar button{border-radius:3px} 
.primary-action{background:#187b50;font-weight:650;padding:11px 16px}.optional-action{background:#27374d}.step-note{color:#b6c4d8;font-size:14px}.step-heading{margin:18px 0 8px;padding-top:12px;border-top:1px solid #354258}.next-action{padding:10px 12px;border-left:3px solid #6bd69b;background:#141d2a}.advanced-tools{margin:10px 0}.advanced-tools>summary{padding:8px 0}.scene-card label{font-weight:550}.scene-card .body>button{background:#27374d}.scene-card .badge{margin-bottom:8px}[hidden]{display:none!important}
.face-thumb{position:relative;background:#0b1019}.face-thumb img{width:100%;height:auto;aspect-ratio:auto;display:block;cursor:default}.face-layer{position:absolute;inset:0;pointer-events:none}.face-box{position:absolute;padding:0!important;margin:0!important;border:2px solid #ff5252!important;background:transparent!important;border-radius:2px!important;pointer-events:auto;cursor:pointer;min-width:0;min-height:0}.face-box.chosen{border-color:#45e77b!important;background:#45e77b20!important}.face-box:focus-visible{outline:2px solid white}.face-thumb.drawing{cursor:crosshair;touch-action:none}.face-thumb.drawing .face-box{pointer-events:none}.face-draw{position:absolute;border:2px dashed #45e77b;pointer-events:none}.face-help{font-size:12px;color:#b6c4d8;margin:6px 0}.scene-card .face-thumb img{object-fit:contain}
</style></head><body><main><h1>Music Video Lip Sync Studio · TBDub</h1><section><h2>1. Open or create a project</h2><label>1. Select an existing project <select id=projects><option value=''>Quick test (no project)</option></select></label><details id=projectcreation style="margin-top:12px"><summary style="font-weight:600;padding:10px 0">Create a new project (only if needed)</summary><form id=pf><label>Project name <input name=name required maxlength=120></label><label>Full video <input name=video type=file accept='video/*'></label><label>Or video Drive path <input name=video_path type=text></label><label>Master song (optional) <input name=song type=file accept='audio/*'></label><label>Or song Drive path <input name=song_path type=text></label><label>Isolated vocals (optional) <input name=vocals type=file accept='audio/*'></label><label>Or vocals Drive path <input name=vocals_path type=text></label><details class=advanced-tools><summary>Optional: smaller test video</summary><fieldset><legend>Compress on your device before upload</legend><label>Video maximum height <select name=test_height><option value=0>Original resolution</option><option value=360>360p</option><option value=480>480p</option><option value=720>720p</option><option value=1080>1080p</option></select></label><label>Test duration from start <select name=test_seconds><option value=0>Full video</option><option value=15>First 15 seconds</option><option value=30>First 30 seconds</option><option value=60>First 60 seconds</option></select></label><label>Test video bitrate <select name=test_bitrate><option value=0>Original / no local compression</option><option value=0.5>0.5 Mbps</option><option value=1>1 Mbps</option><option value=2 selected>2 Mbps</option><option value=4>4 Mbps</option></select></label><small>Choose a reduced resolution or duration to compress locally before uploading. For example, 30 seconds at 2 Mbps is about 8 MB plus overhead. Test copies use 25 fps browser capture, not frame-exact production footage. Original resolution + full duration uploads the original unchanged. Drive paths use server-side reduction.</small><p id=preflightinfo></p></fieldset></details><button class=primary-action>1. Create project</button></form><p id=pmsg></p><progress id=pprogress hidden style='width:100%'></progress><p id=pdetail></p><button id=pstop type=button hidden>Pause upload</button></details><div id=pinfo></div><details><summary>Previous processing results</summary><div id=history></div></details></section><section id=timelinepanel hidden><h2>2. Identify the singer and analyze scenes</h2><div id=targetpanel style="padding:14px;background:#141d2a;border-radius:8px;margin:12px 0"><h3>Reference photo</h3><p id=targetstatus>Upload one clear portrait of the singer.</p><form id=targetform><label>Reference photo <input id=targetphoto name=photo type=file accept="image/jpeg,image/png,image/webp" required></label><button id=targetsubmit class=primary-action type=submit>2. Analyze scenes using this photo</button></form><img id=targetpreview hidden alt="Saved reference photo" style="max-width:180px;max-height:180px;object-fit:contain;margin-top:8px"><p id=targetmessage aria-live=polite></p></div><p id=nextstep class=next-action aria-live=polite>Upload the singer photo to begin.</p><button id=upgradepreviews class=primary-action type=button hidden>Refresh face annotations</button><details class=advanced-tools><summary>Optional: detection settings and refresh</summary><p class=step-note>Use these only if automatic detection needs correction, or if you want to analyze without a reference photo.</p><label>Cut sensitivity <select id=detectmode><option value=balanced>Balanced (music video)</option><option value=conservative>Fewer cuts</option><option value=sensitive>More cuts</option></select></label><div class=toolbar><button id=detect class=optional-action type=button>Analyze scenes</button><button id=redetect class=optional-action type=button>Re-detect scene boundaries</button><button id=reloadtimeline class=optional-action type=button>Refresh view</button></div></details><progress id=analysisprogress hidden></progress><p id=tmsg></p><div id=selectiontools hidden><h2 class=step-heading>3. Review selected scenes</h2><p class=step-note>Green face = included. Red face = excluded. Click a face to include or remove it. Select one face per shot.</p><details class=advanced-tools><summary>Optional: bulk selection and filter</summary><div class=toolbar><button id=selectsuggested class=optional-action type=button>Reset to suggestions</button><button id=selectnone class=optional-action type=button>Clear selection</button><label><input id=onlysuggested type=checkbox> Show suggested only</label></div></details></div><div id=sceneplayer hidden><video id=sourceplayer controls playsinline preload=none></video><p id=previewlabel></p></div><div id=timelinebar style='display:flex;min-height:26px;overflow:hidden'></div><div id=scenes class=grid></div><div id=processingstep hidden><h2 class=step-heading>4. Process selected scenes</h2><div class=toolbar><button type=button id=runqueue class=primary-action>4. Process unfinished scenes</button><button type=button id=resumequeue class=optional-action hidden>Resume unfinished scenes</button><button type=button id=cancelqueue class=optional-action hidden>Stop processing</button></div><p id=qmsg aria-live=polite></p><details id=queuedetails class=advanced-tools><summary>Optional: detailed processing status</summary><div id=qitems></div></details></div></section><section id=reviewpanel hidden><h2>5. Export and watch full video</h2><p class=step-note>Saved results are automatically selected. No scene-by-scene approval is required. Review the complete video first; adjust individual scenes only if needed. Export preserves the full video duration and adjusts only excess or missing audio at the end.</p><p id=reviewsummary></p><details class=advanced-tools id=manualreviews><summary>Optional: compare scenes or override automatic choices</summary><button id=reloadreview class=optional-action type=button>Refresh results</button><div id=reviewlist></div></details><details class=advanced-tools><summary>Optional: export settings</summary><label><input id=allowfallback type=checkbox checked> Keep original footage for unfinished scenes</label><label><input id=deliverymp4 type=checkbox checked> Also create publishing MP4 (H.264 / AAC)</label></details><button id=exportmaster class=primary-action type=button>5. Export full video</button><button id=stopexport class=optional-action type=button hidden>Cancel export</button><p id=exportmsg></p><div id=fullpreview hidden><h3>Full video preview</h3><video id=fullplayer controls playsinline preload=none></video></div><div id=exportfiles></div></section><section><details><summary>Optional: advanced inference settings and single-clip test</summary><p class=step-note>For a quick test, choose a short singing shot. Project processing uses the selected scenes above.</p><h2>Input and settings</h2><form id=f method="post" enctype="multipart/form-data" action="/start">
<input type=hidden name=project_id id=projectid><input type=hidden name=scene_id id=sceneid><input type=hidden name=timeline_revision id=tlrev><p id=chosen></p><button type=button id=manual>Use manual interval</button><label>Video upload <input type=file name=video accept="video/*"></label><label>Or Google Drive path (protected mode only) <input type=text name=video_path placeholder="/content/drive/MyDrive/video.mp4"></label>
<label>Target audio / isolated vocals (optional) <input type=file name=vocals accept="audio/*"></label><label>Or vocals Drive path (protected mode only) <input type=text name=vocals_path placeholder="/content/drive/MyDrive/vocals.wav"></label>
<div class=grid><label>Start (seconds)<br><input type=number name=start value=0 min=0 step=0.01 required></label><label>Maximum duration (seconds; auto-shortened to fit audio)<br><input type=number name=length value=6 min=0.1 max=15 step=0.01 required></label><label>Student steps<br><select name=steps><option>2</option><option>4</option><option>8</option></select></label></div>
<label>Output audio <select name=output_audio><option value=target selected>Uploaded target audio (default)</option><option value=original>Original video audio / project master song</option><option value=driving>Processed driving vocals</option></select></label><p><small>Original preview and generated results use the same selected playback audio for direct comparison. If no target is uploaded, the source video audio is used.</small></p><label><input type=checkbox name=offload checked> CPU offload (recommended for L4)</label><label><input type=checkbox name=separate checked> Separate vocals automatically if no vocal track supplied</label><button id=go disabled>Run sample</button> <button type=button id=stop>Cancel</button><p id=upload></p></form></details></section>
<section><details id=diagnosticdetails><summary>Optional: live console and diagnostics</summary><h2>Live console <button type="button" id="copylogs" style="float:right">Copy log</button></h2><div id=gpu></div><p id=status>Connecting…</p><pre id=logs>Connecting to backend console…</pre></details></section><section><details><summary>Optional: latest individual clip previews and downloads</summary><p id=archivepath></p><div class=grid id=results></div><small>Individual samples use 25 FPS. Use step 5 for the full-video export.</small></details></section></main>
<script>
const $=id=>document.getElementById(id);let sig='',lastLog='',uploading=false,lastStatus='';
$('f').onsubmit=e=>{e.preventDefault();let data=new FormData(e.target);for(const n of ['offload','separate'])data.set(n,e.target.elements[n].checked?'true':'false');let xhr=new XMLHttpRequest();xhr.open('POST','/start');uploading=true;$('go').disabled=true;xhr.upload.onprogress=e=>{$('upload').textContent=e.lengthComputable?'Uploading '+Math.round(e.loaded/e.total*100)+'%':'Uploading…'};xhr.onload=()=>{uploading=false;$('upload').textContent=xhr.status===200?'Job submitted':xhr.responseText};xhr.onerror=()=>{uploading=false;$('upload').textContent='Connection failed; for large videos use Drive path.'};xhr.send(data)};
$('stop').onclick=()=>fetch('/cancel',{method:'POST'});
$('copylogs').onclick=async()=>{const text=$('logs').textContent;try{await navigator.clipboard.writeText(text)}catch(e){const t=document.createElement('textarea');t.value=text;document.body.append(t);t.select();const ok=document.execCommand('copy');t.remove();if(!ok){$('copylogs').textContent='Copy failed';return}}$('copylogs').textContent='Copied';setTimeout(()=>$('copylogs').textContent='Copy log',1500)};
let statusPollBusy=false,lastBatchActive=false;
async function refresh(){if(statusPollBusy)return;statusPollBusy=true;try{let r=await fetch('/status'),s=await r.json();$('gpu').textContent=s.gpu;$('status').textContent=s.status+' | '+s.stage+' | '+Math.round(s.elapsed)+'s elapsed'+(s.effective_duration!=null?' | Clip: '+s.effective_duration.toFixed(2)+'s':'');$('go').disabled=uploading||s.status==='running'||s.batch_active;$('stop').disabled=s.status!=='running'&&!s.batch_active;let l=s.logs.join('\n');if(l!==lastLog){$('logs').textContent=l;$('logs').scrollTop=$('logs').scrollHeight;lastLog=l}if(!s.batch_active&&(lastBatchActive||(s.status==='complete'&&lastStatus!=='complete'))&&$('projectid').value){await selectProject();await loadReview()}lastBatchActive=s.batch_active;lastStatus=s.status;$('archivepath').textContent=s.archive_path?'Drive copy: '+s.archive_path:'';let k=JSON.stringify([s.job_id,s.files,s.file_sizes]);if(k!==sig){$('results').replaceChildren();for(const name of s.files){let div=document.createElement('div'),h=document.createElement('h3'),v=document.createElement('video'),a=document.createElement('a');h.textContent=name;v.controls=true;v.preload='none';v.src='/media/'+s.job_id+'/'+encodeURIComponent(name);a.href=v.src+'?download=true';a.download=name;a.textContent='Download'+(s.file_sizes?.[name]?' · '+(s.file_sizes[name]/1048576).toFixed(1)+' MB':'');div.append(h,v,a);$('results').append(div)}sig=k}}catch(e){$('status').textContent='Connection lost; retrying…'}finally{statusPollBusy=false}}

async function loadProjects(selectId=''){try{let r=await fetch('/projects');if(!r.ok){$('pinfo').textContent='Persistent projects require password protection.';return}let items=await r.json();$('projects').replaceChildren(new Option('Quick test (no project)',''));for(const p of items){$('projects').add(new Option(p.name,p.id));}if(selectId)$('projects').value=selectId;await selectProject();await loadTimeline();await loadQueue();await loadReview()}catch(e){$('pmsg').textContent=String(e)}}
async function selectProject(){let id=$('projects').value;$('projectid').value=id;$('pinfo').textContent=id?'Project opened. Continue to the numbered steps below.':'Select a project, create one, or use the optional single-clip test.';$('history').replaceChildren();if(!id)return;let r=await fetch('/projects/'+id+'/results');if(!r.ok)return;for(const m of await r.json()){let row=document.createElement('p');row.textContent='Start '+m.start+'s | Duration '+m.duration+'s | ';for(const name of Object.keys(m.outputs)){let a=document.createElement('a');a.href='/media/'+m.job_id+'/'+encodeURIComponent(name);a.download=name;a.textContent=name+' ';row.append(a)}$('history').append(row)}}

let timelineData=null;

let reviewToken=0;
async function loadReview(){const pid=$('projectid').value,token=++reviewToken;$('reviewpanel').hidden=!pid;if(!pid)return;try{const [rr,aa]=await Promise.all([fetch('/projects/'+pid+'/results'),fetch('/projects/'+pid+'/approvals')]);if(!rr.ok||!aa.ok)throw Error('Cannot load reviews');const results=await rr.json(),approved=await aa.json();if(token!==reviewToken||pid!==$('projectid').value)return;let root=$('reviewlist');root.replaceChildren();if(!timelineData){root.textContent='Load timeline first';return}const selected=timelineData.scenes.filter(x=>x.selected);$('reviewsummary').textContent=selected.filter(x=>approved[x.id]).length+' / '+selected.length+' selected scenes have saved results ready for export. Remaining scenes use original footage by default.';for(const [i,x] of timelineData.scenes.entries()){let candidates=results.filter(m=>m.scene_id===x.id&&(!configuredTarget||m.target_id===activeTargetId)&&JSON.stringify(m.manual_face||null)===JSON.stringify(x.manual_face||null));if(!x.selected&&!candidates.length&&!approved[x.id])continue;let box=document.createElement('div');box.style.cssText='border-top:1px solid #52617b;padding:12px 0';let h=document.createElement('h3');h.textContent='Scene '+(i+1)+' | '+(approved[x.id]?(approved[x.id].automatic?'Automatically selected':'Manually selected'):'Original / no usable result');box.append(h);let choice=document.createElement('select');choice.add(new Option('Choose a result',''));for(const m of candidates)for(const name of Object.keys(m.outputs)){if(!name.startsWith('result_')||/compar(e|ison)/i.test(name))continue;choice.add(new Option(new Date(m.created*1000).toLocaleString()+' · '+name,JSON.stringify([m.job_id,name])))}if(approved[x.id])choice.value=JSON.stringify([approved[x.id].job_id,approved[x.id].name]);else if(choice.options.length===2)choice.selectedIndex=1;let previews=document.createElement('div');previews.className='grid';let play=document.createElement('button');play.textContent='Compare';play.className='optional-action';play.onclick=()=>{if(!choice.value)return;let [jid,name]=JSON.parse(choice.value);previews.replaceChildren();let videos=[];for(const f of ['original.mp4',name]){let v=document.createElement('video');v.controls=true;v.preload='none';v.src='/media/'+jid+'/'+encodeURIComponent(f);videos.push(v);previews.append(v)}videos[0].muted=true;let sync=document.createElement('button');sync.textContent='Play both from start';sync.onclick=()=>{for(const v of videos){v.currentTime=0;v.play().catch(()=>{})}};previews.append(sync)};let approve=document.createElement('button');approve.textContent='Use this result';approve.className='primary-action';approve.onclick=()=>{if(choice.value){let [jid,name]=JSON.parse(choice.value);setApproval(x.id,jid,name)}};let original=document.createElement('button');original.textContent='Use original footage';original.className='optional-action';original.onclick=()=>setApproval(x.id,null,null);if(choice.options.length>1){box.append(choice,play,approve,original);let auto=document.createElement('button');auto.textContent='Use automatic choice';auto.className='optional-action';auto.onclick=()=>setApproval(x.id,null,null,true);box.append(auto,previews)}else{let note=document.createElement('p');note.textContent='No processed result yet. Complete step 4 first.';box.append(note)}root.append(box)}}catch(e){$('exportmsg').textContent=String(e)}}
async function setApproval(scene_id,job_id,name,automatic=false){try{let r=await fetch('/projects/'+$('projectid').value+'/approve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:timelineData.revision,scene_id,job_id,name,automatic})});let m=await r.json();if(!r.ok)throw Error(m.detail);await loadReview()}catch(e){$('exportmsg').textContent=String(e)}}
let exportPollBusy=false,lastExportList='',previewExportKey='';
async function pollExports(){let pid=$('projectid').value;if(!pid||exportPollBusy)return;exportPollBusy=true;try{let r=await fetch('/projects/'+pid+'/exports');if(!r.ok)return;let data=await r.json();if(pid!==$('projectid').value)return;let e=data.state;$('exportmaster').disabled=e.status==='running'||!timelineData;$('stopexport').disabled=e.status!=='running';$('stopexport').hidden=e.status!=='running';if(e.status!=='idle')$('exportmsg').textContent=e.status+' | '+e.stage+(e.total?' | '+e.done+'/'+e.total:'')+(e.error?' | '+e.error:'');const listKey=JSON.stringify([pid,data.files]);if(listKey===lastExportList)return;lastExportList=listKey;$('exportfiles').replaceChildren();const latest=data.files.find(f=>f.delivery);const player=$('fullplayer');const key=latest?pid+'/'+latest.id:'';if(key!==previewExportKey){previewExportKey=key;player.pause();$('fullpreview').hidden=!latest;if(latest)player.src='/projects/'+pid+'/exports/'+latest.id+'?delivery=true&preview=true';else{player.removeAttribute('src');player.load()}}for(const f of data.files){let a=document.createElement('a');a.href='/projects/'+pid+'/exports/'+f.id;a.textContent='Download master · '+(f.bytes/1048576).toFixed(1)+' MB · '+f.frames+' frames';let p=document.createElement('p');p.append(a);if(f.delivery){let b=document.createElement('a');b.href=a.href+'?delivery=true';b.textContent=' | Download MP4 · '+(f.delivery.bytes/1048576).toFixed(1)+' MB';p.append(b)}let d=document.createElement('small');d.textContent=' | Drive: exports/'+f.id+(f.audio_end_padding_seconds>0.001?' | Audio end silence: '+f.audio_end_padding_seconds.toFixed(3)+'s':'')+(f.audio_end_trim_seconds>0.001?' | Audio end trim: '+f.audio_end_trim_seconds.toFixed(3)+'s':'');p.append(d);$('exportfiles').append(p)}}catch(e){}finally{exportPollBusy=false}}
$('reloadreview').onclick=loadReview;
$('exportmaster').onclick=async()=>{if(!timelineData)return;try{let r=await fetch('/projects/'+$('projectid').value+'/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:timelineData.revision,allow_unapproved:$('allowfallback').checked,delivery_mp4:$('deliverymp4').checked})});let x=await r.json();if(!r.ok)throw Error(x.detail);await pollExports()}catch(e){$('exportmsg').textContent=String(e)}};
$('stopexport').onclick=()=>fetch('/cancel',{method:'POST'});
setInterval(pollExports,3000);


let queueData=null,queueBusy=false,queueSig='';
let queuePollBusy=false;
async function loadQueue(){const id=$('projectid').value;if(!id){queueData=null;$('qitems').replaceChildren();$('resumequeue').hidden=true;$('cancelqueue').hidden=true;return}if(queuePollBusy)return;queuePollBusy=true;try{let r=await fetch('/projects/'+id+'/queue');if(!r.ok)return;let data=await r.json();if(id!==$('projectid').value)return;queueData=data;updateSceneStatus();let q=data.queue;let sig=JSON.stringify(data);$('runqueue').disabled=queueBusy||data.active||!timelineData||!timelineData.scenes.some(x=>x.selected)||timelineData.scenes.some(x=>!x.face_preview);$('resumequeue').disabled=queueBusy||data.active||!q||!q.items.some(x=>['pending','failed','interrupted','cancelled'].includes(x.status));$('resumequeue').hidden=$('resumequeue').disabled;$('cancelqueue').disabled=!data.active;$('cancelqueue').hidden=!data.active;if(sig===queueSig)return;queueSig=sig;$('qitems').replaceChildren();if(!q)return;let done=q.items.filter(x=>x.status==='complete').length;$('qmsg').textContent=done+'/'+q.items.length+' completed'+(data.active?' · Processing':' · Saved')+' · '+q.items.filter(x=>x.reused).length+' reused from saved results';for(const x of q.items){let row=document.createElement('p');row.textContent='Frames '+x.bounds.start_frame+'–'+(x.bounds.end_frame-1)+' | '+x.status+(x.reused?' (reused saved result)':'')+(x.error?' | '+x.error:'');if(x.status==='complete'&&x.job_id){let link=document.createElement('button');link.textContent='Show saved results';link.onclick=()=>selectProject();row.append(' ',link)}$('qitems').append(row)}}catch(e){$('qmsg').textContent=String(e)}finally{queuePollBusy=false}}
async function startQueue(mode,sid=null){if(queueBusy||!timelineData)return;const id=$('projectid').value;queueBusy=true;try{const f=$('f').elements;const payload={revision:timelineData.revision,mode,scene_id:sid,steps:Number(f.steps.value),offload:f.offload.checked,separate:f.separate.checked,output_audio:f.output_audio.value};let r=await fetch('/projects/'+id+'/queue/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});let j=await r.json();if(!r.ok)throw Error(j.detail);$('qmsg').textContent=j.pending===0?'All selected scenes already saved. Continue to step 5.':'Processing '+j.pending+' unfinished scenes; '+j.reused+' existing results reused';if(j.pending===0)await loadReview()}catch(e){$('qmsg').textContent=String(e)}finally{queueBusy=false;await loadQueue()}}
$('runqueue').onclick=()=>startQueue('selected');$('resumequeue').onclick=()=>startQueue('resume');$('cancelqueue').onclick=()=>fetch('/cancel',{method:'POST'});
setInterval(loadQueue,3000);

function manual(){ $('sceneid').value='';$('tlrev').value='';$('chosen').textContent='Manual interval';for(const name of ['start','length'])$('f').elements[name].readOnly=false; }
$('manual').onclick=manual;
async function loadTimeline(){const id=$('projectid').value;configuredTarget=false;activeTargetId=null;$('targetmessage').textContent='';$('targetpreview').hidden=true;$('sourceplayer').pause();$('sceneplayer').hidden=true;$('timelinepanel').hidden=!id;timelineData=null;manual();if(!id){$('scenes').replaceChildren();$('timelinebar').replaceChildren();return;}try{const r=await fetch('/projects/'+id+'/timeline');const t=await r.json();if(!r.ok)throw Error(t.detail);if(id!==$('projectid').value)return;timelineData=t;await loadTarget();renderTimeline();loadReview()}catch(e){$('tmsg').textContent=String(e)}}

let previewEnd=0,previewProject='',thumbGeneration=0,analysisPolling=false,analysisWasRunning=false;
let configuredTarget=false,activeTargetId=null;


async function loadTarget(){
 const pid=$('projectid').value;if(!pid)return;
 try{
  const t=await jsonReq('/projects/'+pid+'/target');if(pid!==$('projectid').value)return;
  configuredTarget=t.configured;activeTargetId=t.id||null;
  $('targetstatus').textContent=t.configured?'Reference saved. Analyze scenes to refresh target annotations.':'Upload a clear photo containing only the singer. The app will find matching appearances automatically.';
  const img=$('targetpreview');img.hidden=!t.has_photo;
  if(t.has_photo)img.src='/projects/'+pid+'/target/photo?v='+encodeURIComponent(t.id);else img.removeAttribute('src');
 }catch(e){$('targetstatus').textContent=String(e)}
}
$('targetform').onsubmit=async e=>{
 e.preventDefault();const pid=$('projectid').value,file=$('targetphoto').files[0],button=$('targetsubmit');
 if(!pid||!file)return;
 if(file.size>12*1024*1024){$('targetmessage').textContent='Reference photo must be under 12 MiB.';return}
 if(configuredTarget&&!confirm('Replace reference photo and clear scene selections?'))return;
 button.disabled=true;$('targetmessage').textContent='Validating reference and preparing face models…';
 try{
  const data=new FormData();data.append('photo',file);
  await jsonReq('/projects/'+pid+'/target',{method:'POST',body:data});
  if(pid!==$('projectid').value)return;
  await loadTimeline();$('targetmessage').textContent='Reference saved. Automatic annotation started below.';
  await requestAnalysis(false);
 }catch(e){$('targetmessage').textContent=String(e)}
 finally{button.disabled=false}
};
function previewScene(x){
 const pid=$('projectid').value,rate=timelineData.video.fps_num/timelineData.video.fps_den,v=$('sourceplayer');
 $('sceneplayer').hidden=false;previewEnd=x.end_frame/rate;
 const play=()=>{v.currentTime=x.start_frame/rate;v.play().catch(()=>{})};
 if(previewProject!==pid){previewProject=pid;v.src='/projects/'+pid+'/source';v.addEventListener('loadedmetadata',play,{once:true})}else if(v.readyState)play();else v.addEventListener('loadedmetadata',play,{once:true});
 $('previewlabel').textContent='Preview '+(x.start_frame/rate).toFixed(2)+'s – '+previewEnd.toFixed(2)+'s';
 $('sceneplayer').scrollIntoView({behavior:'smooth',block:'nearest'});
}
$('sourceplayer').ontimeupdate=()=>{const v=$('sourceplayer');if(previewEnd&&v.currentTime>=previewEnd)v.pause()};
function updateSceneStatus(){
 const items=queueData?.queue?.items||[];
 for(const card of $('scenes').children){const item=items.find(x=>x.scene_id===card.dataset.sid);const e=card.querySelector('.qstate');if(e)e.textContent=item?(' · '+item.status):''}
}

let faceThumbCache=new Map(),faceEditBusy=false,renderedProject='',thumbFetchChain=Promise.resolve();
function getFaceThumb(pid,x){
 const key=pid+'/'+x.id+'/'+(x.face_preview?.key||'legacy');
 if(!faceThumbCache.has(key)){
  const promise=thumbFetchChain.then(()=>fetch('/projects/'+pid+'/thumb/'+x.id+'?image='+encodeURIComponent(x.face_preview?.key||'legacy'))).then(r=>{if(!r.ok)throw Error('HTTP '+r.status);return r.blob()}).then(b=>URL.createObjectURL(b)).catch(e=>{faceThumbCache.delete(key);throw e});
  thumbFetchChain=promise.catch(()=>{});faceThumbCache.set(key,promise);
 }
 return faceThumbCache.get(key);
}
function positionFace(el,box){el.style.left=box[0]*100+'%';el.style.top=box[1]*100+'%';el.style.width=(box[2]-box[0])*100+'%';el.style.height=(box[3]-box[1])*100+'%'}
function faceOverlap(a,b){const area=Math.max(0,Math.min(a[2],b[2])-Math.max(a[0],b[0]))*Math.max(0,Math.min(a[3],b[3])-Math.max(a[1],b[1]));return area/Math.max(1e-9,(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-area)}
async function chooseSceneFace(x,index,box,selected){
 if(faceEditBusy||!timelineData||queueData?.active)return;
 faceEditBusy=true;
 const pid=$('projectid').value;
 try{
  const t=await postJSON('/projects/'+pid+'/timeline/edit',{revision:timelineData.revision,action:'face_select',scene_id:x.id,selected,face_index:index,face_box:box,preview_key:x.face_preview.key});
  if(pid!==$('projectid').value)return;
  timelineData=t;renderTimeline();loadReview();
 }catch(e){$('tmsg').textContent=String(e)}
 finally{faceEditBusy=false}
}
function updateFaceLayer(card,x,eligible){
 const layer=card.querySelector('.face-layer'),preview=x.face_preview;
 layer.replaceChildren();
 if(!preview)return;
 let manual=x.selected?x.manual_face:null,manualIndex=-1;
 if(manual&&manual.frame===preview.frame){
  let best=.35;
  preview.faces.forEach((f,i)=>{const overlap=faceOverlap(f.box,manual.box);if(overlap>best){best=overlap;manualIndex=i}});
 }
 preview.faces.forEach((f,i)=>{
  const selected=!!x.selected&&(manual?manualIndex===i:x.selected_face===i);
  const el=document.createElement('button');el.type='button';el.className='face-box'+(selected?' chosen':'');el.disabled=!eligible;el.title=selected?'Remove this face':'Include this face';el.setAttribute('aria-label',el.title+' '+(i+1));el.setAttribute('aria-pressed',String(selected));positionFace(el,f.box);el.onclick=e=>{e.stopPropagation();chooseSceneFace(x,i,null,!selected)};layer.append(el)
 });
 if(manual&&manual.frame===preview.frame&&manualIndex<0){
  const el=document.createElement('button');el.type='button';el.className='face-box chosen';el.title='Remove manually drawn face';el.setAttribute('aria-label',el.title);positionFace(el,manual.box);el.onclick=()=>chooseSceneFace(x,null,null,false);layer.append(el)
 }
}
function createFaceCard(pid,x){
 const card=document.createElement('article');card.className='scene-card';card.dataset.sid=x.id;
 const wrap=document.createElement('div');wrap.className='face-thumb';
 const img=document.createElement('img');img.alt='Scene thumbnail';img.loading='lazy';
 const layer=document.createElement('div');layer.className='face-layer';wrap.append(img,layer);
 const body=document.createElement('div');body.className='body';
 const title=document.createElement('h3'),badge=document.createElement('div');badge.className='badge';
 const label=document.createElement('span');label.className='face-label';const status=document.createElement('span');status.className='qstate';badge.append(label,status);
 const help=document.createElement('p');help.className='face-help';
 const preview=document.createElement('button');preview.textContent='▶ Preview';preview.className='scene-preview';
 const draw=document.createElement('button');draw.type='button';draw.textContent='Draw face';draw.className='scene-draw';
 const adv=document.createElement('details'),sum=document.createElement('summary');sum.textContent='Optional: edit or retry scene';adv.append(sum);
 const detail=document.createElement('p');detail.className='frame-detail';
 const frame=document.createElement('input');frame.type='number';frame.step='1';frame.style.width='100%';
 for(const [name,act] of [['Split','split'],['Move end','boundary'],['Merge next','merge']]){const z=document.createElement('button');z.textContent=name;z.dataset.action=act;adv.append(z)}
 const retry=document.createElement('button');retry.textContent='Force reprocess this scene';retry.className='scene-retry';adv.append(detail,frame,retry);
 body.append(title,badge,help,preview,draw,adv);card.append(wrap,body);
 card._ui={wrap,img,layer,title,label,help,preview,draw,adv,detail,frame,retry};
 return card;
}
function bindDraw(card,x,eligible){
 const {wrap,img,draw,layer}=card._ui;
 let origin=null,rect=null;
 function clear(){origin=null;rect?.remove();rect=null;wrap.classList.remove('drawing');draw.textContent='Draw face'}
 draw.disabled=!eligible||!x.face_preview;
 draw.onclick=()=>{if(wrap.classList.contains('drawing'))clear();else{wrap.classList.add('drawing');draw.textContent='Cancel drawing'}};
 function point(e){const r=img.getBoundingClientRect();return [Math.max(0,Math.min(1,(e.clientX-r.left)/Math.max(1,r.width))),Math.max(0,Math.min(1,(e.clientY-r.top)/Math.max(1,r.height)))]}
 wrap.onpointerdown=e=>{if(!wrap.classList.contains('drawing')||!img.complete||!img.naturalWidth)return;e.preventDefault();origin=point(e);rect=document.createElement('div');rect.className='face-draw';layer.append(rect);wrap.setPointerCapture(e.pointerId)};
 wrap.onpointermove=e=>{if(!origin)return;const p=point(e);positionFace(rect,[Math.min(origin[0],p[0]),Math.min(origin[1],p[1]),Math.max(origin[0],p[0]),Math.max(origin[1],p[1])])};
 wrap.onpointerup=e=>{if(!origin)return;const p=point(e),box=[Math.min(origin[0],p[0]),Math.min(origin[1],p[1]),Math.max(origin[0],p[0]),Math.max(origin[1],p[1])];clear();if(box[2]-box[0]>=.02&&box[3]-box[1]>=.02)chooseSceneFace(x,null,box,true)};
 wrap.onpointercancel=clear;
}
function renderTimeline(){
 const t=timelineData,pid=$('projectid').value,generation=++thumbGeneration;
 $('scenes').hidden=false;$('timelinebar').hidden=false;
 if(renderedProject!==pid){$('scenes').replaceChildren();renderedProject=pid;for(const [key,promise] of faceThumbCache)if(!key.startsWith(pid+'/')){promise.then(URL.revokeObjectURL).catch(()=>{});faceThumbCache.delete(key)}}
 $('timelinebar').replaceChildren();
 $('detect').textContent=t?'Refresh face annotations':'Analyze scenes without a reference';$('detect').disabled=false;
 $('redetect').disabled=!t;$('selectiontools').hidden=!t;$('processingstep').hidden=!t;
 if(!t){$('upgradepreviews').hidden=true;$('scenes').replaceChildren();$('nextstep').textContent='Upload a reference photo to analyze scenes.';$('tmsg').textContent='No scenes yet.';return}
 const rate=t.video.fps_num/t.video.fps_den,selected=t.scenes.filter(x=>x.selected).length,suggested=t.scenes.filter(x=>configuredTarget?x.target?.label==='target':x.analysis?.label==='candidate').length;
 const missing=t.scenes.some(x=>!x.face_preview);$('upgradepreviews').hidden=!missing;
 $('tmsg').textContent=t.scenes.length+' shots · '+suggested+' suggested · '+selected+' selected';
 $('nextstep').textContent=missing?'Some scenes need interactive previews. Click Refresh face annotations below once.':selected?'Step 3: click red or green face boxes to change your selection, then process.':'Click a face to select it, or use Draw face when none was detected.';
 $('runqueue').textContent='4. Process unfinished scenes ('+selected+' selected)';$('runqueue').disabled=!selected||!!queueData?.active||missing;
 const validKeys=new Set(t.scenes.map(x=>pid+'/'+x.id+'/'+(x.face_preview?.key||'legacy')));
 for(const [key,promise] of faceThumbCache)if(!validKeys.has(key)){promise.then(URL.revokeObjectURL).catch(()=>{});faceThumbCache.delete(key)}
 const old=new Map([...$('scenes').children].map(el=>[el.dataset.sid,el])),keep=new Set();
 for(const [i,x] of t.scenes.entries()){
  const dur=(x.end_frame-x.start_frame)/rate,eligible=dur>=.1&&dur<=15;
  const b=document.createElement('button');b.style.flexGrow=x.end_frame-x.start_frame;b.style.flexBasis='0';b.style.minWidth='2px';b.style.padding='0';b.style.background=x.selected?'#518c69':'#41577b';b.title='Scene '+(i+1);b.onclick=()=>previewScene(x);$('timelinebar').append(b);
  if($('onlysuggested').checked&&!(configuredTarget?x.target?.label==='target':x.analysis?.label==='candidate'))continue;
  const card=old.get(x.id)||createFaceCard(pid,x);keep.add(x.id);card.classList.toggle('selected',!!x.selected);
  const ui=card._ui;ui.title.textContent='Scene '+(i+1)+' · '+dur.toFixed(2)+'s';
  ui.label.textContent=x.selected?'Selected':configuredTarget?({target:'Suggested',review:'Uncertain match',absent:'No reference match'}[x.target?.label]||'Not annotated'):'Not selected';
  ui.help.textContent=!eligible?'Split long shots before processing.':!x.face_preview?'Refresh face annotations to enable face selection.':x.selected?'Click green to remove, or red to select another face.':x.face_preview.faces.length?'Click a red face to include it.':'No face detected. Draw a rectangle around the face.';
  const imageKey=x.face_preview?.key||'legacy';
  if(card.dataset.imageKey!==imageKey){
   card.dataset.imageKey=imageKey;ui.img.alt='Loading preview';
   getFaceThumb(pid,x).then(url=>{if(card.dataset.imageKey===imageKey){ui.img.src=url;ui.img.alt='Scene preview'}}).catch(()=>{if(card.dataset.imageKey===imageKey){ui.img.alt='Preview unavailable';delete card.dataset.imageKey}});
  }
  updateFaceLayer(card,x,eligible);bindDraw(card,x,eligible);
  ui.preview.onclick=()=>previewScene(x);ui.retry.disabled=!eligible||!x.selected;ui.retry.onclick=()=>{if(confirm('Process this scene again? Existing saved results will be kept.'))startQueue('scene',x.id)};
  ui.detail.textContent='Frames '+x.start_frame+'–'+(x.end_frame-1);if(document.activeElement!==ui.frame)ui.frame.value=Math.floor((x.start_frame+x.end_frame)/2);
  for(const z of ui.adv.querySelectorAll('[data-action]')){const act=z.dataset.action;z.disabled=act!=='split'&&i===t.scenes.length-1;z.onclick=()=>editScene(x,act,act==='merge'?null:Number(ui.frame.value))}
  if(!card.isConnected)$('scenes').append(card);
 }
 for(const [id,card] of old)if(!keep.has(id))card.remove();
 updateSceneStatus();
}
async function requestAnalysis(redetect=false){
 const pid=$('projectid').value;if(!pid)return;
 if(redetect&&timelineData&&!confirm('Detect new boundaries? Changed shots need new processing and approval. Previous timeline and results are retained.'))return;
 $('detect').disabled=true;$('redetect').disabled=true;
 try{await postJSON('/projects/'+pid+'/analysis',{mode:$('detectmode').value,redetect,revision:timelineData?.revision||null});analysisWasRunning=true;await pollAnalysis()}catch(e){$('tmsg').textContent=String(e);$('detect').disabled=false;$('redetect').disabled=false}
}
async function pollAnalysis(){
 const pid=$('projectid').value;if(!pid||analysisPolling)return;analysisPolling=true;
 try{const p=await jsonReq('/projects/'+pid+'/analysis');if(pid!==$('projectid').value)return;
 const bar=$('analysisprogress');bar.hidden=p.status!=='running';
 if(p.status==='running'){ $('upgradepreviews').hidden=true;$('selectiontools').hidden=true;$('processingstep').hidden=true;$('nextstep').textContent='Step 2: analyzing video. Review the selection when analysis finishes.';analysisWasRunning=true;$('detect').disabled=true;$('redetect').disabled=true;$('tmsg').textContent=p.stage+(p.total?' · '+p.done+'/'+p.total:'');if(p.total){bar.max=p.total;bar.value=p.done}else bar.removeAttribute('value')}
 else if(analysisWasRunning){$('scenes').hidden=false;$('timelinebar').hidden=false;$('selectiontools').hidden=!timelineData;$('processingstep').hidden=!timelineData;analysisWasRunning=false;$('detect').disabled=false;$('redetect').disabled=false;if(p.status==='complete')await loadTimeline();else $('tmsg').textContent=p.error||'Analysis stopped'}
 }catch(e){}finally{analysisPolling=false}
}
$('detect').onclick=()=>requestAnalysis(false);$('upgradepreviews').onclick=()=>requestAnalysis(false);$('redetect').onclick=()=>requestAnalysis(true);
$('onlysuggested').onchange=renderTimeline;
$('selectsuggested').onclick=()=>editScene({id:''},'select_candidates');

$('selectnone').onclick=()=>editScene({id:''},'select_none');
setInterval(pollAnalysis,1500);
function openScene(x){const t=timelineData,rate=t.video.fps_num/t.video.fps_den,len=(x.end_frame-x.start_frame)/rate;if(len>15||len<0.1){$('tmsg').textContent='Split this scene before inference (0.1–15 seconds).';return}$('sceneid').value=x.id;$('tlrev').value=t.revision;for(const [name,value] of [['start',x.start_frame/rate],['length',len]]){let el=$('f').elements[name];el.value=value.toFixed(2);el.readOnly=true}$('chosen').textContent='Selected timeline scene: frames '+x.start_frame+'–'+(x.end_frame-1);$('f').scrollIntoView({behavior:'smooth'})}
async function editScene(x,action,frame=null,selected=null){const id=$('projectid').value;try{let r=await fetch('/projects/'+id+'/timeline/edit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:timelineData.revision,action,scene_id:x.id,frame,selected})});let t=await r.json();if(!r.ok)throw Error(t.detail);timelineData=t;manual();renderTimeline();loadReview()}catch(e){$('tmsg').textContent=String(e)}}
$('reloadtimeline').onclick=loadTimeline;

$('projects').onchange=()=>{selectProject();loadTimeline().then(loadReview);queueSig='';loadQueue()};


let pauseProjectUpload=false;

let preparedVideo=null;
function resetPreparedVideo(){preparedVideo=null;const el=$('preflightinfo');if(el)el.textContent='';}
async function prepareLocalVideo(file,height,seconds,bitrate,show){
 if(!window.MediaRecorder||!window.AudioContext||!HTMLCanvasElement.prototype.captureStream)throw Error('Local video compression is not supported by this browser. Use desktop Chrome or Edge, or a Drive path. Original file was not uploaded.');
 const key=[file.name,file.size,file.lastModified,height,seconds,bitrate].join('|');
 if(preparedVideo&&preparedVideo.key===key)return preparedVideo.file;
 const url=URL.createObjectURL(file),v=document.createElement('video');v.preload='auto';v.playsInline=true;v.src=url;
 const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d',{alpha:false});
 let audio=null,stream=null,rec=null,frameId=null,timer=null,abortTimer=null,source=null,monitor=null;
 const parts=[];
 try{
  show('Reading local video metadata (no upload)',0,0,0,null);
  await new Promise((resolve,reject)=>{let t=setTimeout(()=>reject(Error('Local video metadata timed out')),30000);v.onloadedmetadata=()=>{clearTimeout(t);resolve()};v.onerror=()=>{clearTimeout(t);reject(Error('Browser cannot decode this video; original was not uploaded'))};});
  const total=Math.min(seconds||v.duration,v.duration);
  if(!Number.isFinite(total)||total<=0||!v.videoWidth||!v.videoHeight)throw Error('Invalid local video duration or dimensions');
  const scale=height?Math.min(1,height/v.videoHeight):1;
  canvas.width=Math.max(2,Math.floor(v.videoWidth*scale/2)*2);canvas.height=Math.max(2,Math.floor(v.videoHeight*scale/2)*2);
  // A test derivative uses a 25 fps browser capture; timestamps and original audio are captured together.
  // Source frame-exact production mode is intentionally left untouched.
  stream=canvas.captureStream(25);
  audio=new AudioContext();await audio.resume();
  source=audio.createMediaElementSource(v);const dest=audio.createMediaStreamDestination();source.connect(dest);
  monitor=audio.createGain();monitor.gain.value=0;source.connect(monitor);monitor.connect(audio.destination);
  for(const t of dest.stream.getAudioTracks())stream.addTrack(t);
  const candidates=['video/webm;codecs=vp8,opus','video/webm;codecs=vp9,opus','video/mp4'];
  const mime=candidates.find(x=>MediaRecorder.isTypeSupported(x));
  if(!mime)throw Error('No supported browser video encoder. Original file was not uploaded.');
  rec=new MediaRecorder(stream,{mimeType:mime,videoBitsPerSecond:bitrate*1000000,audioBitsPerSecond:128000});
  const started=performance.now();
  const result=new Promise((resolve,reject)=>{
   rec.ondataavailable=e=>{if(e.data.size)parts.push(e.data)};
   rec.onerror=e=>reject(Error('Browser encoder failed: '+(e.error?.message||'unknown error')));
   rec.onstop=()=>resolve(new Blob(parts,{type:rec.mimeType||mime}));
   const stop=()=>{v.pause();if(rec.state!=='inactive')rec.stop()};
   v.onended=stop;
   v.onerror=()=>{stop();reject(Error('Video decoding failed'))};
   const tick=()=>{
    if(pauseProjectUpload){stop();reject(Error('Local preparation cancelled; nothing uploaded'));return}
    if(v.currentTime>=total||v.ended){stop();return}
    if(v.readyState>=2)ctx.drawImage(v,0,0,canvas.width,canvas.height);
    frameId=requestAnimationFrame(tick);
   };
   timer=setInterval(()=>{
    if(pauseProjectUpload){stop();reject(Error('Local preparation cancelled; nothing uploaded'));return}
    const elapsed=(performance.now()-started)/1000,done=Math.min(v.currentTime,total);
    $('pmsg').textContent='Compressing locally (no upload) | '+Math.floor(done/total*100)+'%';
    $('pprogress').max=total;$('pprogress').value=done;
    $('pdetail').textContent=done.toFixed(1)+' / '+total.toFixed(1)+' seconds of video | Estimated remaining: '+(done>0?Math.ceil((total-done)*elapsed/done)+'s':'calculating')+' | Keep this tab visible';
    if(done>=total||v.ended)stop();
   },250);
   abortTimer=setTimeout(()=>{stop();reject(Error('Local encoding timed out; original was not uploaded'))},Math.max(60000,(total*3+30)*1000));
   rec.start(500);
   v.play().then(()=>{frameId=requestAnimationFrame(tick)}).catch(e=>{stop();reject(Error('Local playback failed: '+e.message))});
  });
  const blob=await result;
  if(pauseProjectUpload)throw Error('Local preparation cancelled; nothing uploaded');
  if(blob.size<1024||blob.size>=file.size)throw Error('Compression did not reduce the file size. Select a shorter duration or lower bitrate; original was not uploaded.');
  const ext=mime.includes('mp4')?'mp4':'webm';
  const reduced=new File([blob],file.name.replace(/\.[^.]+$/,'')+'-local-test.'+ext,{type:blob.type,lastModified:file.lastModified});
  preparedVideo={key,file:reduced};
  $('preflightinfo').textContent='Local test copy: '+(file.size/1048576).toFixed(1)+' MiB → '+(reduced.size/1048576).toFixed(1)+' MiB | '+canvas.width+' × '+canvas.height+' | 25 fps capture | Original never uploaded';
  return reduced;
 }finally{
  clearInterval(timer);clearTimeout(abortTimer);if(frameId!==null)cancelAnimationFrame(frameId);
  v.pause();if(rec&&rec.state!=='inactive')rec.stop();if(stream)for(const t of stream.getTracks())t.stop();
  if(source)source.disconnect();if(monitor)monitor.disconnect();if(audio)await audio.close().catch(()=>{});
  v.removeAttribute('src');v.load();URL.revokeObjectURL(url);
 }
}


$('pstop').onclick=()=>{pauseProjectUpload=true;$('pmsg').textContent='Pausing after current chunk…'};
async function hashBuffer(buf){return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',buf)),x=>x.toString(16).padStart(2,'0')).join('')}
async function jsonReq(url,opts={}){const r=await fetch(url,opts);let j;try{j=await r.json()}catch(e){throw Error('HTTP '+r.status)}if(!r.ok)throw Error(typeof j.detail==='string'?j.detail:JSON.stringify(j.detail));return j}
async function postJSON(url,data){return jsonReq(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})}
const sleepUpload=ms=>new Promise(r=>setTimeout(r,ms));
async function uploadLarge(file,role,show){
 // Fingerprint includes file identity and samples from both ends. Each transmitted chunk has its own SHA-256.
 const edge=65536,first=await file.slice(0,edge).arrayBuffer(),last=await file.slice(Math.max(0,file.size-edge)).arrayBuffer();
 const fingerprint=await hashBuffer(new TextEncoder().encode(JSON.stringify([file.name,file.size,file.lastModified,await hashBuffer(first),await hashBuffer(last)])));
 const init=await postJSON('/uploads/init',{name:file.name,size:file.size,fingerprint});
 let offset=init.offset,initial=offset,started=performance.now();
 function report(){let speed=(offset-initial)/Math.max(.001,(performance.now()-started)/1000);show('Uploading '+role+(initial?' (resumed)':''),offset,file.size,speed,speed>0?(file.size-offset)/speed:null)}
 report();
 if(!init.sealed){
  while(offset<file.size){
   if(pauseProjectUpload)throw Error('Upload paused. Select the same files and click Create project to resume.');
   const end=Math.min(file.size,offset+init.chunk_size),data=await file.slice(offset,end).arrayBuffer(),digest=await hashBuffer(data);
   let ok=false;
   for(let tries=0;tries<5&&!ok;tries++){
    try{const j=await jsonReq('/uploads/'+init.id+'/chunk?offset='+offset,{method:'POST',headers:{'Content-Type':'application/octet-stream','X-Chunk-SHA256':digest},body:data});offset=j.offset;ok=true}
    catch(e){await sleepUpload(1000*(tries+1));try{const p=await jsonReq('/uploads/'+init.id);if(p.offset===end){offset=end;ok=true}else if(p.offset!==offset)throw Error('Unexpected server upload offset')}catch(_){}if(tries===4&&!ok)throw Error('Upload interrupted. Select the same files and retry to resume.')}
   }
   report();
  }
  await postJSON('/uploads/'+init.id+'/finish',{size:file.size});
 }
 return init.id;
}
$('pf').onsubmit=async e=>{
 e.preventDefault();const button=e.target.querySelector('button');button.disabled=true;pauseProjectUpload=false;$('pstop').hidden=false;
 const rid=Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
 const data=new FormData(e.target);data.set('request_id',rid);
 const start=performance.now();let finished=false,timer=null;
 const bar=$('pprogress');bar.hidden=false;bar.removeAttribute('value');
 const fmt=n=>Math.max(0,n).toFixed(1),mb=n=>fmt(n/1048576)+' MiB',sec=n=>Math.round(n)+'s';
 function show(stage,done,total,speed,eta){
   $('pmsg').textContent=stage+' | Elapsed '+sec((performance.now()-start)/1000);
   if(total>0){bar.max=total;bar.value=done;$('pdetail').textContent=Math.floor(100*done/total)+'% of current stage | '+mb(done)+' / '+mb(total)+(speed>0?' | '+fmt(speed/1048576)+' MiB/s':'')+(Number.isFinite(eta)?' | Estimated remaining for this stage: '+sec(eta):'')}
   else{bar.removeAttribute('value');$('pdetail').textContent='Duration not measurable yet; operation active.'}
 }
 async function finish(pid){if(finished)return;finished=true;clearInterval(timer);show('Project saved',1,1,0,0);button.disabled=false;await loadProjects(pid);$('projectcreation').open=false}
 async function failed(msg){if(finished)return;finished=true;clearInterval(timer);button.disabled=false;bar.hidden=true;$('pmsg').textContent=msg}
 try{
   const height=Number(data.get('test_height')),seconds=Number(data.get('test_seconds')),bitrate=Number(data.get('test_bitrate'))||2;
   const video=data.get('video');
   if(video instanceof File&&video.size&&(height||seconds)){
     $('pstop').textContent='Cancel local preparation / pause upload';
     const reduced=await prepareLocalVideo(video,height,seconds,bitrate,show);
     data.set('video',reduced);data.set('local_test','true');
   }
   data.delete('test_bitrate');
   for(const role of ['video','song','vocals']){const file=data.get(role);if(file instanceof File&&file.size){const id=await uploadLarge(file,role,show);data.set(role+'_upload_id',id)}data.delete(role)}
   if(pauseProjectUpload)throw Error('Upload paused. Click Create project to resume.');
   $('pstop').hidden=true;show('Preparing project',0,0,0,null);
   let missing=0;
   timer=setInterval(async()=>{if(finished)return;try{let p=await jsonReq('/projects/progress/'+rid,{cache:'no-store'});if(finished)return;show(p.stage+(p.role?' · '+p.role:''),p.done,p.total,p.speed,p.eta);if(p.status==='failed')await failed(p.error||'Project creation failed');else if(p.status==='complete')await finish(p.project_id);else if(!p.status&&++missing>120)await failed('Server did not start project creation. Check project list before retrying.');else if(p.status)missing=0}catch(err){if(!finished)$('pdetail').textContent='Progress connection interrupted; checking again…'}},1000);
   try{const res=await fetch('/projects',{method:'POST',body:data});if(finished)return;if([502,504,524].includes(res.status)){$('pmsg').textContent='Tunnel response timed out; checking server progress';return}const m=await res.json();if(!res.ok)throw Error(m.detail||res.status);await finish(m.id)}catch(err){if(err instanceof TypeError){$('pmsg').textContent='Connection interrupted; checking server progress';return}await failed('Project creation failed: '+err)}
 }catch(err){await failed(String(err))}finally{$('pstop').hidden=true;if(finished||!timer)button.disabled=false}
};

loadProjects();

setInterval(refresh,2000);refresh();
</script></body></html>"""
