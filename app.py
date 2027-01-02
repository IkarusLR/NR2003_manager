import ctypes
import sys

from nr2003.api import Api
from nr2003.paths import ASSETS_DIR


if __name__ == "__main__":
    import webview

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("nr2003.manager.app")
    # Impede mais de uma instância do programa ao mesmo tempo
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "NR2003_Manager_SingleInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        sys.exit(0)

    api = Api()
    html_file = ASSETS_DIR / "index.html"
    icon_file = ASSETS_DIR / "nr2k3n.ico"

    win_w, win_h = 1640, 980

    # Calcula a posição central no monitor principal
    x = y = None
    if webview.screens:
        screen = webview.screens[0]
        x = max(0, int((screen.width - win_w) / 2))
        y = max(0, int((screen.height - win_h) / 2))

    window = webview.create_window(
        f"NR2k3 {api._translate('app_title', 'Season & Race Results Manager')}",
        url=str(html_file),
        js_api=api,
        width=win_w,
        height=win_h,
        x=x,
        y=y,
        min_size=(960, 620),
        frameless=True,
        easy_drag=False,
    )
    api.set_window(window)
    try:
        webview.start(icon=str(icon_file) if icon_file.exists() else None, debug=False)
    finally:
        api._car_images.close()
