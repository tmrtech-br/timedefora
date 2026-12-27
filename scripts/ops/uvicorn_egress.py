import logging, logging.handlers, os
import sys
sys.path.insert(0, os.getcwd())
import uvicorn
os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs'), exist_ok=True)
lg = logging.getLogger('locaplay.db_egress')
lg.setLevel(logging.INFO)
h = logging.handlers.RotatingFileHandler(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs', 'db-egress.log'), maxBytes=10_000_000, backupCount=20, encoding='utf-8')
h.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
lg.addHandler(h)
lg.propagate = False
uvicorn.run('app.main:app', host='127.0.0.1', port=8000, workers=1)
