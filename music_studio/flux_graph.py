"""FLUX.2 dev reference-conditioned API graph, adapted from the official FP8 editor template.
Base model, no optional turbo LoRA; explicit output size, ordered reference conditioning.
"""
def flux_graph(models,reference_count=2):
    if type(reference_count) is not int or not 1<=reference_count<=4:
        raise ValueError("Reference count must be 1–4")
    graph={}
    def add(id,cls,**inputs):
        graph[str(id)]={"class_type":cls,"inputs":inputs}
        return [str(id),0]
    model=add(1,"UNETLoader",unet_name=models["transformer"],weight_dtype="default")
    clip=add(2,"CLIPLoader",clip_name=models["encoder"],type="flux2",device="default")
    vae=add(3,"VAELoader",vae_name=models["vae"])
    text=add(4,"CLIPTextEncode",clip=clip,text="")
    conditioning=add(5,"FluxGuidance",conditioning=text,guidance=4.0)
    bindings={"prompt":[["4","text"]],"seed":[["6","noise_seed"]],
              "width":[["8","width"],["9","width"]],
              "height":[["8","height"],["9","height"]]}
    for index in range(reference_count):
        base=20+index*4
        image=add(base,"LoadImage",image="example.png")
        scaled=add(base+1,"ImageScaleToTotalPixels",image=image,upscale_method="area",megapixels=1.0,resolution_steps=1)
        latent=add(base+2,"VAEEncode",pixels=scaled,vae=vae)
        conditioning=add(base+3,"ReferenceLatent",conditioning=conditioning,latent=latent)
        bindings["reference_"+str(index+1)]=[[str(base),"image"]]
    noise=add(6,"RandomNoise",noise_seed=42)
    sampler=add(7,"KSamplerSelect",sampler_name="euler")
    sigmas=add(8,"Flux2Scheduler",steps=20,width=1280,height=736)
    empty=add(9,"EmptyFlux2LatentImage",width=1280,height=736,batch_size=1)
    guider=add(10,"BasicGuider",model=model,conditioning=conditioning)
    sampled=add(11,"SamplerCustomAdvanced",noise=noise,guider=guider,sampler=sampler,sigmas=sigmas,latent_image=empty)
    decoded=add(12,"VAEDecode",samples=sampled,vae=vae)
    add(13,"SaveImage",images=decoded,filename_prefix="ALINA/keyframe")
    return graph,bindings,"13"

def register_flux(registry,models,revision,reference_count=2):
    graph,bindings,node=flux_graph(models,reference_count)
    return registry.register("flux",graph,bindings,node,{"source":"https://github.com/Comfy-Org/workflow_templates/blob/main/templates/image_flux2_fp8.json","revision":revision,"adaptation":"base FLUX.2 FP8, explicit output geometry, chained ReferenceLatent nodes, no turbo LoRA"})
