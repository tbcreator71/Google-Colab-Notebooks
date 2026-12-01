from pathlib import Path
source=Path(__file__).with_name('tbdub_studio.py').read_text(encoding='utf-8')
# CPU-only integration smoke test with synthetic media and a mock TBDub model.
# Runs the real API, queue, FFmpeg and export code without downloading weights.
import tempfile, types, sys, os, time, subprocess, json, base64, uuid
from pathlib import Path
from fastapi.testclient import TestClient
def cpu_smoke(source):
    def ff(*args):
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,args)],check=True,timeout=120)
    def wait_until(fn,timeout=180):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            value=fn()
            if value: return value
            time.sleep(.2)
        raise TimeoutError('CPU smoke test timed out')
    with tempfile.TemporaryDirectory(prefix='tbdub-smoke-') as tmp:
        root=Path(tmp); env={'TBDUB_ARCHIVE':str(root/'archive'),'TBDUB_WORK':str(root/'work'),'TBDUB_PASSWORD':'smoke-test-only'}
        previous={k:os.environ.get(k) for k in env}
        os.environ.update(env)
        mod=types.ModuleType('tbdub_cpu_smoke_'+uuid.uuid4().hex)
        sys.modules[mod.__name__]=mod
        try:
            (root/'work').mkdir()
            exec(compile(source,'tbdub_studio.py','exec'),mod.__dict__)
            original_run=mod.run
            def mock_run(*args,**kwargs):
                if str(args[0])==str(mod.PY) and 'inference.py' in args:
                    src=args[args.index('--video')+1];out=Path(args[args.index('--output-dir')+1])
                    ff('-i',src,'-vf','hflip','-an','-c:v','libx264','-pix_fmt','yuv420p',out/'generated.mp4')
                    return
                return original_run(*args,**kwargs)
            mod.run=mock_run
            video=root/'source.mp4';song=root/'song.wav';vocals=root/'vocals.wav'
            ff('-f','lavfi','-i','testsrc2=size=128x72:rate=24','-t','2','-an','-c:v','libx264','-pix_fmt','yuv420p',video)
            ff('-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','2.1',song)
            ff('-f','lavfi','-i','sine=frequency=880:sample_rate=48000','-t','2.1',vocals)
            client=TestClient(mod.app,headers={'Authorization':'Basic '+base64.b64encode(b'studio:smoke-test-only').decode('ascii')})
            def get(url):
                res=client.get(url);assert res.status_code==200,res.text;return res.json()
            def post(url,**kw):
                res=client.post(url,**kw);assert res.status_code==200,res.text;return res.json()
            assert TestClient(mod.app).get('/projects').status_code==401
            assert mod.effective_duration(10,0,10,9.9,10)==9.88
            with video.open('rb') as v,song.open('rb') as a,vocals.open('rb') as b:
                pm=post('/projects',data={'name':'CPU smoke'},files={'video':('source.mp4',v,'video/mp4'),'song':('song.wav',a,'audio/wav'),'vocals':('vocals.wav',b,'audio/wav')})
            pid=pm['id'];base='/projects/'+pid
            assert len(get('/projects'))==1
            t=post(base+'/detect',data={'threshold':100,'min_frames':12})
            assert t['video']['frames']==48 and t['video']['fps_num']==24
            if len(t['scenes'])==1:
                t=post(base+'/timeline/edit',json={'revision':t['revision'],'action':'split','scene_id':t['scenes'][0]['id'],'frame':24})
            assert len(t['scenes'])>=2
            x=t['scenes'][0]
            t=post(base+'/timeline/edit',json={'revision':t['revision'],'action':'select','scene_id':x['id'],'selected':True})
            assert client.get(base+'/thumb/'+x['id']).status_code==200
            assert client.post(base+'/export',json={'revision':t['revision']}).status_code==400
            post(base+'/queue/start',json={'revision':t['revision'],'steps':2,'output_audio':'target'})
            def finished():
                q=get(base+'/queue')
                return q['queue'] if not q['active'] else None
            q=wait_until(finished)
            assert all(i['status']=='complete' for i in q['items']),q
            item=q['items'][0];jid=item['job_id']
            # Simulate interruption after the verified result was committed.
            q['items'][0]['status']='processing';mod.save_queue(pid,q)
            assert get(base+'/queue')['queue']['items'][0]['status']=='complete'
            m=get(base+'/results')[0];name=next(k for k in m['outputs'] if k.startswith('result_'))
            assert m['output_audio']=='target'
            output=mod.ROOT/'results'/jid/name
            # Verify actual target audio rather than merely the metadata.
            import array
            samples=array.array('h',subprocess.check_output(['ffmpeg','-v','error','-i',str(output),'-map','0:a:0','-ac','1','-ar','16000','-f','s16le','-']))
            crossings=sum(a<=0<b for a,b in zip(samples,samples[1:]))
            hz=crossings/(len(samples)/16000)
            assert 840<hz<920,hz
            post(base+'/approve',json={'revision':t['revision'],'scene_id':x['id'],'job_id':jid,'name':name})
            assert x['id'] in get(base+'/approvals')
            post(base+'/export',json={'revision':t['revision'],'delivery_mp4':True})
            def exported():
                e=get(base+'/exports')
                return e if e['state']['status']!='running' else None
            e=wait_until(exported)
            assert e['state']['status']=='complete',e
            f=e['files'][0]
            assert f['frames']==48 and f['verified_original_frames']>0 and 'delivery' in f
            assert client.get(base+'/exports/'+f['id']+'?delivery=true').status_code==200
            master=mod.project_path(pid)/'exports'/f['id']/'master.mkv'
            samples=array.array('h',subprocess.check_output(['ffmpeg','-v','error','-i',str(master),'-map','0:a:0','-ac','1','-ar','16000','-f','s16le','-']))
            hz=sum(a<=0<b for a,b in zip(samples,samples[1:]))/(len(samples)/16000)
            assert 420<hz<460,hz
            print('PASS: auth, project persistence, detection, timeline editing, queue, recovery, target audio, approvals, original frame hashes, master song, MKV and MP4.',flush=True)
        finally:
            sys.modules.pop(mod.__name__,None)
            for k,v in previous.items():
                if v is None: os.environ.pop(k,None)
                else: os.environ[k]=v

cpu_smoke(source)
