# ROS2 Static Analysis Workspace

## Environment

- WSL2 Ubuntu 24.04
- ROS2 Jazzy
- LLVM/Clang 18.1.3
- rclcpp 28.1.22
- SVF
- Lotus
- Clang Static Analyzer

## Directory Structure

- tools: 已有静态分析工具的软链接
- dependencies: 公共第三方源码
- build: 公共库编译目录
- bitcode: 公共 LLVM Bitcode
- benchmarks: 测试程序源代码
- experiments: 静态分析实验结果
- projects: 自主开发的分析工具
- scripts: 自动化脚本
- docs: 研究文档

## rclcpp Source

Path: dependencies/ros2/jazzy/rclcpp
Version: 28.1.22
Commit: 3aa906a2c7ad13d1623b31a55731993f56538e72

## Current Status

- 已完成工作区目录整理
- 已建立工具软链接
- 已归档历史实验
- 已下载 rclcpp 官方源码
- 尚未编译 rclcpp
- 尚未生成公共 Bitcode
