"""Optional visual WebRTC proof without reading a physical camera/microphone."""
import asyncio
import json
from pathlib import Path

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from livekit import rtc
from PIL import Image, ImageDraw, ImageFont

from classroom.provider import require_configuration
from classroom.services import issue_access
from scheduling.models import Booking


class Command(BaseCommand):
    help = "Publish a labelled synthetic image as the marked demo teacher; replaces that teacher's other connection."

    def add_arguments(self, parser):
        parser.add_argument("--seconds", type=int, default=60)

    def handle(self, *args, **options):
        require_configuration()
        if settings.DATABASES["default"]["HOST"] != "127.0.0.1" or not 5 <= options["seconds"] <= 120:
            raise CommandError("Local demonstration only; choose 5 to 120 seconds.")
        path = Path(settings.BASE_DIR) / ".local" / "stage-five-demo.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        booking = Booking.objects.select_related("teacher").get(pk=data["booking_id"], is_demo=True, teacher__email="teacher-demo@example.test")
        access = issue_access(booking.teacher, booking.pk)
        self.stdout.write("Publishing a labelled synthetic image. No camera, microphone or recording. The other demo teacher connection is replaced.")
        async_to_sync(self.publish)(access, options["seconds"])

    async def publish(self, access, seconds):
        room = rtc.Room()
        try:
            await asyncio.wait_for(room.connect(access["url"], access["token"]), timeout=15)
            source = rtc.VideoSource(640, 360)
            track = rtc.LocalVideoTrack.create_video_track("labelled-synthetic-image", source)
            await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA))
            font_path = str(Path(settings.BASE_DIR) / "assets/fonts/NotoSans-Regular.ttf")
            font = ImageFont.truetype(font_path, 26)
            small = ImageFont.truetype(font_path, 19)
            for frame_number in range(seconds * 10):
                frame = Image.new("RGBA", (640, 360), "#e1ecd6")
                draw = ImageDraw.Draw(frame)
                draw.rectangle((22, 22, 618, 338), outline="#183e37", width=2)
                draw.text((45, 65), "DARS / LOCAL WEBRTC TEST", fill="#183e37", font=font)
                draw.text((45, 135), "SYNTHETIC IMAGE / NO CAMERA", fill="#183e37", font=small)
                draw.text((45, 180), "No microphone. No recording.", fill="#425947", font=small)
                draw.text((45, 235), f"Frame: {frame_number:04d}", fill="#183e37", font=small)
                draw.ellipse((480, 235, 530, 285), fill="#9bbd68" if frame_number % 20 < 10 else "#183e37")
                source.capture_frame(rtc.VideoFrame(640, 360, rtc.VideoBufferType.RGBA, frame.tobytes()))
                await asyncio.sleep(.1)
        finally:
            await room.disconnect()
