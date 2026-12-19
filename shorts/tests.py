import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from PIL import Image

from .services import generate_news_short


@skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg required")
class ShortRenderTests(SimpleTestCase):
    @patch("shorts.services._short_script", return_value="News briefing.")
    @patch("shorts.services._anchor_video_candidates")
    @patch("shorts.services._speech_mp3")
    def test_render_vertical_video_with_anchor_and_audio(self, speech, candidates, script):
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            root = Path(directory)
            source = root / "source.webp"
            Image.new("RGB", (320, 240), "navy").save(source)
            anchor = root / "anchor.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=120x200:r=30:d=1", "-c:v", "libx264", "-threads", "2", str(anchor)], check=True, timeout=30)
            candidates.return_value = [anchor]
            def make_audio(**kwargs):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(kwargs["output_path"])], check=True, timeout=30)
            speech.side_effect = make_audio
            item = SimpleNamespace(title="Headline", body="Article body", representative_image=SimpleNamespace(path=str(source)))
            stages = []
            output, narration = generate_news_short(content=item, task_id=1, progress=stages.append)
            self.assertEqual(stages, ["prepare", "script", "speech", "anchor", "render"])
            result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output)], capture_output=True, text=True, check=True, timeout=30)
            streams = json.loads(result.stdout)["streams"]
            video = next(s for s in streams if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"], video["codec_name"]), (1080, 1920, "h264"))
            self.assertTrue(any(s["codec_type"] == "audio" for s in streams))
            self.assertEqual(narration, "News briefing.")
