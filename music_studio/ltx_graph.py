"""Explicit local A2V API graph derived from the official two-stage distilled graph.
No prompt enhancer, API text encoder, or optional bypass: image and audio are mandatory.
Dimensions supplied by Studio are final dimensions; latent stage one is half size.
"""
from pathlib import Path

def a2v_graph(models):
    g={}
    def add(id,cls,**inputs):
        g[str(id)]={"class_type":cls,"inputs":inputs}
        return [str(id),0]
    def out(id,index=0): return [str(id),index]
    model=add(1,"UNETLoader",unet_name=models["transformer"],weight_dtype="default")
    clip=add(2,"CLIPLoader",clip_name=models["encoder"],type="ltxv",device="default")
    vae=add(3,"VAELoader",vae_name=models["video_vae"])
    avae=add(4,"VAELoader",vae_name=models["audio_vae"])
    upscale=add(5,"LatentUpscaleModelLoader",model_name=models["upscaler"])
    image=add(6,"LoadImage",image="example.png")
    audio=add(7,"LoadAudio",audio="example.wav")
    positive=add(8,"CLIPTextEncode",clip=clip,text="")
    negative=add(9,"CLIPTextEncode",clip=clip,text="")
    conditioning=add(10,"LTXVConditioning",positive=positive,negative=negative,frame_rate=25)
    prepared=add(11,"LTXVPreprocess",image=image,img_compression=18)
    empty=add(12,"EmptyLTXVLatentVideo",width=640,height=384,length=129,batch_size=1)
    first=add(13,"LTXVImgToVideoInplace",vae=vae,image=prepared,latent=empty,strength=.7,bypass=False)
    encoded=add(14,"LTXVAudioVAEEncode",audio=audio,audio_vae=avae)
    mask=add(15,"SolidMask",value=0,width=1024,height=1024)
    frozen=add(16,"SetLatentNoiseMask",samples=encoded,mask=mask)
    combined=add(17,"LTXVConcatAVLatent",video_latent=first,audio_latent=frozen)
    def sample(base,latent,sigmas,sampler):
        noise=add(base,"RandomNoise",noise_seed=42)
        guider=add(base+1,"CFGGuider",model=model,positive=conditioning,negative=out(10,1),cfg=1)
        select=add(base+2,"KSamplerSelect",sampler_name=sampler)
        schedule=add(base+3,"ManualSigmas",sigmas=sigmas)
        sampled=add(base+4,"SamplerCustomAdvanced",noise=noise,guider=guider,sampler=select,sigmas=schedule,latent_image=latent)
        return add(base+5,"LTXVSeparateAVLatent",av_latent=sampled)
    stage1=sample(20,combined,"1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0","euler_ancestral")
    bigger=add(30,"LTXVLatentUpsampler",samples=stage1,upscale_model=upscale,vae=vae)
    second=add(31,"LTXVImgToVideoInplace",vae=vae,image=image,latent=bigger,strength=1,bypass=False)
    frozen2=add(32,"SetLatentNoiseMask",samples=frozen,mask=mask)
    combined2=add(33,"LTXVConcatAVLatent",video_latent=second,audio_latent=frozen2)
    stage2=sample(40,combined2,"0.909375, 0.725, 0.421875, 0.0","euler")
    decoded=add(50,"VAEDecodeTiled",samples=stage2,vae=vae,tile_size=512,overlap=64,temporal_size=128,temporal_overlap=32)
    video=add(51,"CreateVideo",images=decoded,audio=audio,fps=25,bit_depth=8)
    add(52,"SaveVideo",video=video,filename_prefix="video/ALINA_a2v",format="auto",codec="auto")
    bindings={"image":[["6","image"]],"audio":[["7","audio"]],"prompt":[["8","text"]],"seed":[["20","noise_seed"],["40","noise_seed"]],"width":[["12","width"]],"height":[["12","height"]],"frames":[["12","length"]],"fps":[["10","frame_rate"],["51","fps"]]}
    return g,bindings,"52"

def register_a2v(registry,models,revision):
    graph,bindings,node=a2v_graph(models)
    return registry.register("a2v",graph,bindings,node,{"source":"https://github.com/Lightricks/ComfyUI-LTXVideo/blob/master/example_workflows/2.5/LTX-2.5_A2V_Two_Stage_Distilled.json","revision":revision,"adaptation":"explicit local API graph; no text enhancer; mandatory image; frozen audio both stages; stage-one dimensions"})

def i2v_graph(models):
    """Same official distilled schedules, with generated audio latents instead of frozen input."""
    graph,bindings,node=a2v_graph(models)
    for key in ("7","14","15","16","32"):
        del graph[key]
    graph["14"]={"class_type":"LTXVEmptyLatentAudio","inputs":{"audio_vae":["4",0],"frames_number":129,"frame_rate":25,"batch_size":1}}
    graph["17"]["inputs"]["audio_latent"]=["14",0]
    graph["33"]["inputs"]["audio_latent"]=["25",1]
    # The final music video uses the master song, so skip decoding synthesized audio.
    del graph["51"]["inputs"]["audio"]
    graph["52"]["inputs"]["filename_prefix"]="video/ALINA_i2v"
    del bindings["audio"]
    bindings["frames"].append(["14","frames_number"])
    bindings["fps"].append(["14","frame_rate"])
    return graph,bindings,node

def register_i2v(registry,models,revision):
    graph,bindings,node=i2v_graph(models)
    return registry.register("i2v",graph,bindings,node,{"source":"https://github.com/Lightricks/ComfyUI-LTXVideo/blob/master/example_workflows/2.5/LTX-2.5_T2V_I2V_Two_Stage_Distilled.json","revision":revision,"adaptation":"mandatory image; generated audio latent; silent video output; stage-one dimensions"})
