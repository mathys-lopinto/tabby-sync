from django.conf import settings


def theme(request):
    return {
        "tabby_default_palette": getattr(settings, "TABBY_DEFAULT_PALETTE", "tabby"),
    }
