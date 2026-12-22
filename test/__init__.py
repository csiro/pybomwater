import os

# Tests must not download BoM's 80 MB station list: use the shipped cache.
os.environ.setdefault('PYBOMWATER_CACHE_REFRESH', '0')
