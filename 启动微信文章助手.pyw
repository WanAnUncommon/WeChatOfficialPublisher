import subprocess
import sys
from pathlib import Path
from tkinter import Tk, messagebox


def launch():
    # 双击 .pyw 时 Windows 可能选用全局 Python，优先切换到项目环境。
    root_dir = Path(__file__).resolve().parent
    environment = root_dir / ".venv"
    pythonw = environment / "Scripts" / "pythonw.exe"
    if pythonw.is_file() and Path(sys.prefix).resolve() != environment.resolve():
        subprocess.Popen([str(pythonw), str(Path(__file__).resolve())], cwd=root_dir)
        return

    from wechat_publisher.gui import open_window

    open_window()


if __name__ == "__main__":
    try:
        launch()
    except Exception as error:
        window = Tk()
        window.withdraw()
        messagebox.showerror("启动失败", f"{error}\n\n请检查 README 中的安装步骤。", parent=window)
        window.destroy()
