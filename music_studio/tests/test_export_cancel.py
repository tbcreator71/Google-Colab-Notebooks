"""Cancellation regression tests with real child processes and synthetic media."""
import sys
import time
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from music_studio.media import run, assemble
from music_studio.queue import Cancelled
from music_studio.project import Project

class CancellationTests(unittest.TestCase):
    def test_running_child_terminated(self):
        cancel=threading.Event()
        with tempfile.TemporaryDirectory() as tmp:
            marker=Path(tmp)/"started"
            finished=Path(tmp)/"finished"
            command="import pathlib,time; pathlib.Path("+repr(str(marker))+").touch(); time.sleep(60); pathlib.Path("+repr(str(finished))+").touch()"
            def trigger():
                deadline=time.monotonic()+10
                while not marker.exists() and time.monotonic()<deadline: time.sleep(.02)
                cancel.set()
            worker=threading.Thread(target=trigger)
            worker.start()
            started=time.monotonic()
            try:
                with self.assertRaises(Cancelled):
                    run(sys.executable,"-c",command,cancel=cancel,timeout=20)
            finally: worker.join()
            self.assertTrue(marker.exists())
            self.assertFalse(finished.exists())
            self.assertLess(time.monotonic()-started,15)

    def test_cancelled_export_not_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project=Project(root/"projects")
            pid=project.create("Cancellation")
            cancel=threading.Event()
            cancel.set()
            with self.assertRaises(Cancelled):
                assemble(root/"master.wav",[],{},root/"final.mp4",root,cancel=cancel)
            self.assertFalse((root/"final.mp4").exists())
            with patch.object(project,"asset_path",return_value=root/"master.wav"), patch("music_studio.project.assemble",side_effect=Cancelled):
                with self.assertRaises(Cancelled):
                    project.export(pid,{},root,cancel=cancel)
            self.assertEqual(list((project.project(pid)/"exports").iterdir()),[])

if __name__=="__main__": unittest.main()
