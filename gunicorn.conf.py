"""Gunicorn configuration for the XBRL CS Filing Tool."""

import multiprocessing

# Server socket
bind = '127.0.0.1:5000'

# Worker processes
workers = 4
worker_class = 'sync'

# Timeouts
timeout = 120
keepalive = 5
graceful_timeout = 30

# Logging
accesslog = '-'
errorlog = '-'
loglevel = 'info'

# Security
limit_request_line = 8190
limit_request_fields = 100
limit_request_field_size = 8190

# Process naming
proc_name = 'xbrl-cs-tool'

# Max requests per worker to prevent memory leaks
max_requests = 5000
max_requests_jitter = 500
