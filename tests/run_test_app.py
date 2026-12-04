"""Minimal PySide6/QML test app for qt-pilot end-to-end testing.

The probe's log (INFO and up) goes to stderr, which the tests capture as the
app log, so they can check what the probe logs (and that it never logs a
masked field's content).
"""

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtWidgets import QApplication

from qt_pilot import install


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = QApplication(sys.argv)
    engine = QQmlApplicationEngine()

    qml_file = Path(__file__).parent / "test_app.qml"
    engine.load(QUrl.fromLocalFile(str(qml_file)))

    if not engine.rootObjects():
        print("ERROR: failed to load QML", file=sys.stderr)
        sys.exit(1)

    install(engine)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
