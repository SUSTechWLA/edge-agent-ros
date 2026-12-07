ARG BASE_IMAGE=edge-agent-ros/base:jazzy-harmonic
FROM ${BASE_IMAGE} AS interfaces
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ENV PYTHONPATH="" PYTHONUNBUFFERED=1 PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/usr/local/sbin"
WORKDIR /opt/edge
COPY src/edge_interfaces src/edge_interfaces
RUN source /opt/ros/jazzy/setup.bash && colcon build --merge-install --packages-select edge_interfaces --cmake-args -DCMAKE_BUILD_TYPE=Release -DPython3_EXECUTABLE=/usr/bin/python3
FROM interfaces AS runtime
COPY src/edge_core src/edge_core
COPY src/edge_gateway src/edge_gateway
COPY src/edge_perception_cpp src/edge_perception_cpp
RUN source /opt/ros/jazzy/setup.bash && source install/setup.bash && MAKEFLAGS=-j3 colcon build --merge-install --packages-select edge_core edge_gateway edge_perception_cpp --cmake-args -DCMAKE_BUILD_TYPE=Release
COPY sim sim
RUN source /opt/ros/jazzy/setup.bash && cmake -S sim -B /tmp/edge-sim-build -DCMAKE_INSTALL_PREFIX=/opt/edge -DCMAKE_BUILD_TYPE=Release && cmake --build /tmp/edge-sim-build --parallel 2 && cmake --install /tmp/edge-sim-build
COPY tests tests
COPY client client
COPY perception perception
COPY navigation navigation
COPY calibration calibration
COPY exploration exploration
COPY console console
ENV PYTHONPATH=/opt/edge
COPY edge_contracts edge_contracts
COPY agent agent
COPY plugins/skills plugins/skills
COPY ros_adapter ros_adapter
COPY scripts/lingao_control scripts/lingao_control
COPY scene scene
COPY evidence evidence
COPY sessions_plugin sessions_plugin
ARG EDGE_REVISION=unknown
ENV EDGE_REVISION=${EDGE_REVISION}
LABEL org.opencontainers.image.revision=${EDGE_REVISION}
COPY docker/entrypoint.sh /usr/local/bin/edge-entrypoint
RUN sed -i 's/\r$//' /usr/local/bin/edge-entrypoint && chmod +x /usr/local/bin/edge-entrypoint && mkdir -p /var/lib/edge-agent /evidence
ENTRYPOINT ["/usr/local/bin/edge-entrypoint"]
CMD ["ros2", "node", "list"]
