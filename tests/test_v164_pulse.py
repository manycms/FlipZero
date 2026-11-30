"""Privacy-preserving Pulse client; no live network calls."""
from __future__ import annotations
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from cleaner.config import Settings, SettingsStore
from cleaner.telemetry import PulseTelemetry, EVENT_URL
from cleaner.version import APP_VERSION


def test_opt_in_off_by_default_and_persisted():
    with tempfile.TemporaryDirectory() as td:
        store = SettingsStore(Path(td)/'settings.json')
        assert store.load().analytics_enabled is False
        x = store.load()
        x.analytics_enabled = True
        store.save(x)
        assert store.load().analytics_enabled is True
        data = json.loads((Path(td)/'settings.json').read_text())
        assert 'telegram' not in data and data['analytics_enabled'] is True


def test_opt_in_events_and_local_id_cleanup():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td)/'pulse-id.txt'
        captured=[]
        p=PulseTelemetry(enabled=False, id_path=path, sender=captured.append)
        p.send('launch'); assert not captured and not path.exists()
        # Use a synchronous stand-in for daemon threads to avoid flaky timing.
        import cleaner.telemetry as module
        class ThreadFake:
            def __init__(self, target, **kw): self.target=target
            def start(self): self.target()
        with patch.object(module.threading, 'Thread', ThreadFake):
            p.change_consent(True)
            assert len(captured)==1
            assert captured[0]['event']=='launch'
            assert captured[0]['version']==APP_VERSION
            ident=captured[0]['install_id']
            assert len(ident)==32 and path.exists()
            p.send('pass', mode='manual', issues=True)
            assert captured[1]=={'event':'pass','install_id':ident,'version':APP_VERSION,'mode':'manual','issues':True}
            p.send('pass', mode='invalid')
            assert len(captured)==2
            p.heartbeat_if_due()
            p.heartbeat_if_due()
            assert len(captured)==2  # consent already recorded initial launch; next heartbeat is in 24h
            p.change_consent(False)
            assert not path.exists()
            p.send('launch')
            assert len(captured)==2
            p.change_consent(True)
            assert captured[-1]['install_id']!=ident


