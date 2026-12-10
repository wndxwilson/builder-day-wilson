"""Start the browser workcell locally."""
import argparse
import webbrowser


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',default=8040,type=int)
    parser.add_argument('--database')
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--secure-cookie',action='store_true')
    args = parser.parse_args()
    import uvicorn
    from sim.asgi import create_app
    config = uvicorn.Config(create_app(args.database, secure_cookie=args.secure_cookie),
                            host=args.host, port=args.port, access_log=False)
    with config.bind_socket() as sock:
        sock.listen()
        if args.open:
            webbrowser.open(f'http://{args.host}:{sock.getsockname()[1]}/')
        uvicorn.Server(config).run(sockets=[sock])


if __name__=='__main__':
    main()
