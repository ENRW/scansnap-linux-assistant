"""Fortschritt pro Scanauftrag im KDE-Systemabschnitt, ohne Beleginhalte."""
import logging


class Progress:
    def __init__(self, mode):
        self.mode = mode
        self.bus = None
        self.view = None
        try:
            import dbus

            self.bus = dbus.SessionBus(private=True)
            service = "org.kde.JobViewServer"
            server = self.bus.get_object(service, "/JobViewServer", introspect=False)
            path = dbus.Interface(server, service).requestView(
                "ScanSnap Linux Assistant", "scanner", 0, signature="ssi", timeout=2)
            job = self.bus.get_object(service, path, introspect=False)
            self.view = dbus.Interface(job, "org.kde.JobViewV2")
        except Exception:
            logging.info("KDE-Fortschritt nicht verfügbar. Desktopmeldungen bleiben aktiv.")
            self.close()

    def update(self, label, percent=None):
        if self.view is None:
            return
        try:
            self.view.setInfoMessage(f"{self.mode} · {label}", signature="s", ignore_reply=True)
            if percent is not None:
                self.view.setPercent(max(0, min(100, int(percent))), signature="u", ignore_reply=True)
            self.bus.flush()
        except Exception:
            logging.info("KDE-Fortschrittsanzeige wurde beendet.")
            self.close()

    def close(self, error=""):
        try:
            if self.view is not None:
                self.view.terminate(f"{self.mode} · {error}" if error else "",
                                    signature="s", ignore_reply=True)
                self.bus.flush()
        except Exception:
            pass
        finally:
            self.view = None
            if self.bus is not None:
                try:
                    self.bus.close()
                except Exception:
                    pass
                self.bus = None
