from .base import Adapter


def get_adapter(platform, cfg, browser):
    if platform == "youtube":
        from .youtube import YouTubeAdapter as A
    elif platform == "telegram":
        from .telegram import TelegramAdapter as A
    elif platform == "snapchat":
        from .snapchat import SnapchatAdapter as A
    elif platform == "mastodon":
        from .mastodon import MastodonAdapter as A
    elif platform == "instagram":
        from .instagram import InstagramAdapter as A
    elif platform == "facebook":
        from .facebook import FacebookAdapter as A
    elif platform == "access_monitor":
        from .access_monitor import AccessMonitorAdapter as A
    else:
        raise ValueError(f"no adapter for platform {platform!r}")
    return A(cfg, browser)


__all__ = ["Adapter", "get_adapter"]
