"""Keep WSLg candidate rendering in the focused Qt window."""
import os


# 在 WSLg 中按需启用本地拼音输入，尊重用户已有的输入法设置。
def configure_input_method():
    # WSLg can place the separate GTK IBus candidate window off screen.
    # Request plain key events and use libpinyin directly in the Qt editor.
    if (os.getenv("WSL_DISTRO_NAME") and not os.getenv("QT_IM_MODULE")
            and not os.getenv("QT_IM_MODULES") and "fcitx" not in os.getenv("XMODIFIERS", "")):
        os.environ["QT_IM_MODULE"] = "compose"
