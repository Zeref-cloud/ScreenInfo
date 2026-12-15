"""Readable names for common Android TV and Fire TV apps."""
NAMES = {
    "com.google.android.youtube.tv": "YouTube", "com.amazon.firetv.youtube": "YouTube",
    "com.google.android.youtube.tvmusic": "YouTube Music", "com.netflix.ninja": "Netflix",
    "com.amazon.amazonvideo.livingroom": "Prime Video", "com.amazon.avod": "Prime Video",
    "com.disney.disneyplus": "Disney+", "com.spotify.tv.android": "Spotify", "com.plexapp.android": "Plex",
    "com.apple.atve.androidtv.appletv": "Apple TV", "com.hulu.livingroomplus": "Hulu", "com.wbd.stream": "Max",
    "org.videolan.vlc": "VLC", "org.xbmc.kodi": "Kodi", "tv.twitch.android.app": "Twitch",
    "com.amazon.cloud9": "Silk browser", "com.android.chrome": "Chrome", "com.google.android.apps.mediashell": "Google Cast",
    "com.google.android.apps.tv.launcherx": "Home", "com.google.android.tvlauncher": "Home",
    "com.google.android.leanbacklauncher": "Home", "com.amazon.tv.launcher": "Home", "com.android.tv.settings": "Settings",
    "com.google.android.backdrop": "Screensaver", "com.google.android.apps.tv.dreamx": "Screensaver",
    "com.android.vending": "Play Store",
}


def nice(pkg: str | None) -> str | None:
    if not pkg:
        return None
    if pkg in NAMES:
        return NAMES[pkg]
    skip = {"com", "org", "net", "tv", "android", "app", "google", "androidtv", "apps", "leanback", "mobile"}
    parts = [p for p in pkg.split(".") if p not in skip]
    return (parts[-1] if parts else pkg).replace("_", " ").capitalize()
