import sys

from PySide6 import QtWidgets


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("EMC-3D")
    from .gui.main_window import MainWindow
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
