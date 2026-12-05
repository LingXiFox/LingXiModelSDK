cmake_minimum_required(VERSION 3.20)
project(lingxi_consumer CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# The installed package is header-only and links the core library the consumer
# obtained itself, exactly as a host application would.
add_executable(consumer consumer.cpp)
target_include_directories(consumer PRIVATE "REPO/sdk/cpp/include" "REPO/core/include")
target_link_directories(consumer PRIVATE "REPO/core/target/debug")
target_link_libraries(consumer PRIVATE lingxi_core)
