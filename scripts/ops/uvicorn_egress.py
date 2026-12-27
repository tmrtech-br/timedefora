import logging, logging.handlers, os
import sys
sys.path.insert(0, os.getcwd())
import uvicorn
lg = logging.getLogger('locaplay.db_egress')
lg.setLevel(logging.INFO)
try:
    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
    os.makedirs(log_dir, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(os.path.join(log_dir, 'db-egress.log'), maxBytes=10_000_000, backupCount=20, encoding='utf-8')
except OSError as exc:
    print(f'AVISO: log de egress indisponivel ({type(exc).__name__}); usando stderr.', file=sys.stderr)
    h = logging.StreamHandler(sys.stderr)
h.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
lg.addHandler(h)
lg.propagate = False
uvicorn.run('app.main:app', host='127.0.0.1', port=8000, workers=1)
