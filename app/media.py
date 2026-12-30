"""Gemeinsame ffmpeg-Bausteine."""

# Hochgeladene Dateien sind fremde Daten. Playlist-Formate wie HLS oder concat könnten ffmpeg dazu
# bringen, andere Dateien oder Adressen zu öffnen, deshalb sind nur echte Audio-Container und nur
# der direkte Dateizugriff erlaubt.
FORMATS = "mp3,mov,mp4,m4a,3gp,3g2,mj2,flac,wav,w64,ogg,matroska,webm,aac,asf,aiff"
SAFE_INPUT = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]

EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".mp4", ".flac", ".wav", ".ogg", ".oga",
    ".opus", ".webm", ".mka", ".wma", ".aif", ".aiff",
}  # fmt: skip
