"""Browser acceptance with deterministic mocked HTTP, not live model inference."""
import json
import time
import unittest
from pathlib import Path
from playwright.sync_api import sync_playwright,expect

HTML=Path(__file__).resolve().parents[1]/"studio.html"
BASE="/api/projects/demo"
SCENES=[dict(id=f"s{i:04}",start_frame=i*125,end_frame=(i+1)*125,
             mode="cinematic",prompt="Concert shot",seed=i) for i in range(51)]

class SimpleBrowser(unittest.TestCase):
    def test_mobile_start_reconnect_review_finish(self):
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            page=browser.new_page(viewport={"width":320,"height":800})
            errors=[];starts=[];resumes=[];state={"row":None,"revision":0}
            page.on("pageerror",lambda e:errors.append(str(e)))
            def row(status,stage):
                state["revision"]+=1
                return dict(id="run1",project="demo",status=status,stage=stage,
                    revision=state["revision"],options={"target":"export","height":1080,"consent":False},
                    stages={})
            def route(r):
                from urllib.parse import urlparse
                path=urlparse(r.request.url).path
                method=r.request.method
                payload={}
                if path=="/":
                    return r.fulfill(content_type="text/html",body=HTML.read_text())
                if path=="/api/projects": payload=[{"id":"demo","name":"Demo"}]
                elif path=="/api/artists": payload=[]
                elif path=="/api/build": payload={"version":"test","revision":"123456789012"}
                elif path=="/api/director/provider": payload={"configured":False}
                elif path=="/api/operation": payload={"status":"idle","logs":[]}
                elif path=="/api/telemetry": payload={"gpus":[]}
                elif path==BASE: payload={"id":"demo","name":"Demo","assets":{},"scenes":SCENES,"visual_direction":{"concept":"Concert"}}
                elif path==BASE+"/config": payload={}
                elif path==BASE+"/runs":
                    if method=="POST":
                        starts.append(r.request.post_data_json)
                        state["row"]=row("running","image")
                        payload={"run":"run1"}
                    else: payload=[state["row"]] if state["row"] else []
                elif path==BASE+"/runs/run1/events":
                    # Simulate a proxy that cannot deliver SSE.
                    return r.fulfill(status=503,body="stream unavailable")
                elif path==BASE+"/runs/run1": payload=state["row"]
                elif path==BASE+"/runs/run1/review":
                    payload={"approval":"exact-review","media":{kind:{"scenes":[{"scene":s["id"],"version":"version-"+kind} for s in SCENES]} for kind in ("images","videos")}}
                elif path==BASE+"/runs/run1/resume":
                    resumes.append(r.request.post_data_json)
                    state["row"]=row("complete","export")
                    state["row"]["stages"]["export"]={"status":"complete","output":{"id":"final"}}
                    payload={"run":"run1"}
                elif path.endswith("/creative-brief"): payload=r.request.post_data_json
                elif "/queue/" in path: payload={"items":[]}
                elif "/results/" in path or "/exports/final" in path: return r.fulfill(status=204)
                elif path.endswith("/director/revisions"): payload={"base_revision":"rev","revisions":[]}
                elif path.endswith("/production"): payload={"revision":None,"bible":{"cast":[],"groups":[]}}
                elif path.endswith("/artist/status"): payload={"references":[],"attached":False}
                elif path.endswith("/history") or path.endswith("/exports"): payload=[]
                return r.fulfill(json=payload)
            page.route("http://studio.test/**",route)
            page.goto("http://studio.test/")
            expect(page.locator("#projects option")).to_have_count(1)
            page.locator("#open").click()
            expect(page.locator("#simpleConcept")).to_have_value("Concert")
            expect(page.locator("#simpleStatus")).to_have_text("Ready")
            expect(page.locator("#director")).not_to_be_visible()
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),321)
            page.locator("#simpleRun").evaluate("(el)=>{el.click();el.click()}")
            expect(page.locator("#simpleRun")).to_be_disabled()
            expect(page.locator("#simpleCancel")).to_be_visible()
            self.assertEqual(len(starts),1)
            page.reload()
            expect(page.locator("#simpleCancel")).to_be_visible()
            self.assertEqual(len(starts),1)
            state["row"]=row("blocked","review")
            expect(page.locator("#simpleReview video")).to_have_count(51,timeout=10000)
            expect(page.locator("#simpleRun")).to_have_text("Review & finish")
            page.locator("#simpleRun").click()
            expect(page.locator("#simpleDownload")).to_be_visible(timeout=10000)
            self.assertEqual(resumes,[{"approved_media":"exact-review"}])
            self.assertEqual(len(starts),1)
            self.assertEqual(errors,[])
            browser.close()

if __name__=="__main__": unittest.main()
