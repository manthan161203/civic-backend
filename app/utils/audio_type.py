"""Which audio format a voice note really is, read from its first bytes.

The file name and the declared content type are the client's word; the bytes are not. Each
format here was sent to the Gemini transcription model and accepted (checked live on
2026-12-04): what phones record (M4A, AAC), what browsers record (WebM), and the common
formats besides.
"""

from typing import Optional

# Bytes 4-8 of an MP4 or M4A file; bytes 0-4 are the box size.
_MP4_FILE_TYPE_BOX = b"ftyp"
_EBML_HEADER = b"\x1a\x45\xdf\xa3"
_FRAME_SYNC_BYTE = 0xFF
# The second byte of an AAC ADTS header: 12 sync bits, then layer bits that are always 00.
_ADTS_SECOND_BYTE_MASK = 0xF6
_ADTS_SECOND_BYTE = 0xF0
# The second byte of an MPEG audio frame: the last 3 of the 11 sync bits.
_MPEG_SECOND_BYTE_MASK = 0xE0


def detect_audio_type(audio_bytes: bytes) -> Optional[str]:
    """The MIME type to send Gemini for these bytes, or None if they are not accepted audio."""
    header = audio_bytes[:12]
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "audio/wav"
    if header[:4] == b"OggS":
        return "audio/ogg"
    if header[:4] == b"fLaC":
        return "audio/flac"
    if header[4:8] == _MP4_FILE_TYPE_BOX:
        return "audio/mp4"
    if header[:4] == _EBML_HEADER:
        return "audio/webm"
    if header[:3] == b"ID3":
        return "audio/mp3"
    if len(header) >= 2 and header[0] == _FRAME_SYNC_BYTE:
        # ADTS is checked first: its sync bits would also pass the MPEG frame check.
        if header[1] & _ADTS_SECOND_BYTE_MASK == _ADTS_SECOND_BYTE:
            return "audio/aac"
        if header[1] & _MPEG_SECOND_BYTE_MASK == _MPEG_SECOND_BYTE_MASK:
            return "audio/mp3"
    return None
