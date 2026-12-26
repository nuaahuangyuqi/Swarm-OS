import argparse
import asyncio

from .config import load_config
from .daemon import AgentDaemon


def main():
    parser = argparse.ArgumentParser(description="M2 设备代理")
    parser.add_argument("--config", default="configs/agent.yaml")
    args = parser.parse_args()
    asyncio.run(AgentDaemon(load_config(args.config)).run())


if __name__ == "__main__":
    main()
