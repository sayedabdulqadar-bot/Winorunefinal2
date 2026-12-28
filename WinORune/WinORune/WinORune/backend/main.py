#!/usr/bin/env python3
"""Main entry point for the WinORune oncall AI agent API server."""

import logging

from api_server import main as run_api_server
from src.oncall_agent.config import get_config
from src.oncall_agent.utils import setup_logging


def main():
    """Run the WinORune API server."""
    config = get_config()
    setup_logging(level=config.log_level)
    logging.getLogger(__name__).info("Starting WinORune Oncall AI Agent API server")
    run_api_server()


if __name__ == "__main__":
    main()