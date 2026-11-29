"""CLI entry point for `python3 -m ros_adapter.edge_adapter_wheeled`."""

import sys

from ros_adapter.edge_adapter_wheeled.ros_node import run_ros_node


if __name__ == "__main__":
    raise SystemExit(run_ros_node(sys.argv[1:]))
