"""Real HakiScribe API with a scripted ASR provider (no cloud keys needed)."""
import itertools, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "hakiscribe-backend"))
from app.services import transcription
from app.services.transcription import TranscriptionProvider, TranscriptionResult

LINES = itertools.cycle([
    "All rise. Calling the matter, ELC case number 112 of 2025.",
    "Yes counsel, appearances please.",
    "May it please Your Honour, I appear for the applicant.",
    "My Lord, I appear for the respondent.",
    "With your leave My Lord, we pray that the application be allowed.",
    "The matter will be mentioned on 12th January. I so order.",
])

class Scripted(TranscriptionProvider):
    async def transcribe_chunk(self, audio_bytes, language_hint=None):
        return TranscriptionResult(text=next(LINES), confidence=0.9)

transcription.get_provider = lambda: Scripted()
from app.main import app  # noqa: E402
