cmake_minimum_required(VERSION 3.20)
project(susmus-gui LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTORCC ON)

find_package(Qt6 REQUIRED COMPONENTS Widgets)

add_executable(susmus-gui
    src/main.cpp
    src/mainwindow.cpp
    src/mainwindow.h
    assets/susmus.qrc
)

target_link_libraries(susmus-gui PRIVATE Qt6::Widgets)
target_compile_options(susmus-gui PRIVATE -Wall -Wextra -O2)
