cmake_minimum_required(VERSION 3.16)
project(edge_perception_cpp)

find_package(ament_cmake REQUIRED)
find_package(nav_msgs REQUIRED)
find_package(rclcpp REQUIRED)
find_package(rosgraph_msgs REQUIRED)
find_package(sensor_msgs REQUIRED)
find_package(std_msgs REQUIRED)
find_package(std_srvs REQUIRED)
find_library(JSON_C_LIBRARY json-c REQUIRED)

add_library(edge_perception_component STATIC
  src/edge_perception_node.cpp
  src/slam_gnss_bridge_node.cpp
)
target_compile_features(edge_perception_component PUBLIC cxx_std_20)
target_compile_definitions(edge_perception_component PRIVATE EDGE_PERCEPTION_LIBRARY_ONLY)
target_compile_options(edge_perception_component PRIVATE -O3 -Wall -Wextra -Wpedantic)
target_include_directories(edge_perception_component PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>
  PRIVATE src
)
ament_target_dependencies(
  edge_perception_component
  nav_msgs
  rclcpp
  rosgraph_msgs
  sensor_msgs
  std_msgs
  std_srvs
)
target_link_libraries(edge_perception_component ${JSON_C_LIBRARY})

add_executable(edge_perception_node src/edge_perception_node.cpp)
target_compile_features(edge_perception_node PRIVATE cxx_std_20)
target_compile_options(edge_perception_node PRIVATE -O3 -Wall -Wextra -Wpedantic)
target_include_directories(edge_perception_node PRIVATE include src)
ament_target_dependencies(
  edge_perception_node
  nav_msgs
  rclcpp
  rosgraph_msgs
  sensor_msgs
  std_msgs
  std_srvs
)

add_executable(slam_gnss_bridge_node src/slam_gnss_bridge_node.cpp)
target_compile_features(slam_gnss_bridge_node PRIVATE cxx_std_20)
target_compile_options(slam_gnss_bridge_node PRIVATE -O3 -Wall -Wextra -Wpedantic)
target_include_directories(slam_gnss_bridge_node PRIVATE include src)
ament_target_dependencies(
  slam_gnss_bridge_node
  nav_msgs
  rclcpp
  rosgraph_msgs
  sensor_msgs
  std_msgs
  std_srvs
)
target_link_libraries(slam_gnss_bridge_node ${JSON_C_LIBRARY})

add_library(edge_fast_grid SHARED src/fast_local_planner_capi.cpp)
target_compile_features(edge_fast_grid PRIVATE cxx_std_20)
target_compile_options(edge_fast_grid PRIVATE -O3 -Wall -Wextra -Wpedantic)
target_include_directories(edge_fast_grid PRIVATE include src)

install(TARGETS edge_perception_component edge_fast_grid ARCHIVE DESTINATION lib LIBRARY DESTINATION lib)
install(TARGETS edge_perception_node slam_gnss_bridge_node DESTINATION lib/${PROJECT_NAME})
install(DIRECTORY include/ DESTINATION include)
ament_export_include_directories(include)
ament_export_libraries(edge_perception_component ${JSON_C_LIBRARY})
ament_export_dependencies(nav_msgs rclcpp rosgraph_msgs sensor_msgs std_msgs std_srvs)

if(BUILD_TESTING)
  enable_testing()
  add_executable(perception_core_test test/perception_core_test.cpp)
  target_compile_features(perception_core_test PRIVATE cxx_std_20)
  target_compile_options(perception_core_test PRIVATE -O3 -Wall -Wextra -Wpedantic)
  target_include_directories(perception_core_test PRIVATE include src)
  add_test(NAME perception_core_contract COMMAND perception_core_test)
endif()

ament_package()
