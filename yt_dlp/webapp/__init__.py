def main():
    import sys

    from .server import run_server

    run_server(sys.argv[1:])
