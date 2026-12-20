"""Run the optional local verifier, or emit its runtime descriptor to stdout."""
import argparse
import json
from .provider import VisitMemory, serve, spool


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--db",required=True)
    args.add_argument("--samples",required=True)
    args.add_argument("--source",required=True)
    args.add_argument("--clock",required=True)
    args.add_argument("--port",type=int,default=8150)
    args.add_argument("--manifest",action="store_true")
    options = args.parse_args()
    memory = VisitMemory(options.db,spool(options.samples),source=options.source,clock=options.clock)
    descriptor = memory.manifest(options.port)
    if options.manifest:
        print(json.dumps(descriptor))
        return
    with serve(memory,options.port) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
