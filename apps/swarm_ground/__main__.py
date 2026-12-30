import argparse

import uvicorn

from .config import load_config
from .daemon import GroundDaemon


def main():
    parser = argparse.ArgumentParser(description="M1 地面站")
    parser.add_argument("--config", default="configs/ground.yaml")
    config = load_config(parser.parse_args().config)
    uvicorn.run(GroundDaemon(config).app, host=config.listen_host, port=config.listen_port, workers=1,
                ssl_certfile=config.ssl_certfile, ssl_keyfile=config.ssl_keyfile, ws="websockets-sansio", ws_max_size=262144)


if __name__ == "__main__":
    main()
