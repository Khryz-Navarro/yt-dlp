import sys

from .server import run_server

if __name__ == '__main__':
    run_server(sys.argv[1:])
