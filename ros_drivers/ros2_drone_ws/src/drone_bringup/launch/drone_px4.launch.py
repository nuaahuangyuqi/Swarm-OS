from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.substitutions import FindPackageShare
from launch_ros.actions import Node


def generate_launch_description():
    config = LaunchConfiguration("config")
    return LaunchDescription([
        DeclareLaunchArgument("config", default_value=PathJoinSubstitution(
            [FindPackageShare("drone_bringup"), "config", "sitl.yaml"])),
        Node(
            package="drone_px4_node",
            executable="drone_px4_node",
            name="drone_px4_node",
            output="screen",
            parameters=[config],
        ),
    ])
