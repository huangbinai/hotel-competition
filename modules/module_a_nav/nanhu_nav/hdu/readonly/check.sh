#!/bin/bash
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
    echo '请使用 bash check.sh 单独运行' >&2
    return 2
fi
cd -- "$(dirname -- "$0")" || exit 1
scope=()
if [[ "${1:-}" == --map-only || "${1:-}" == --map-tf ]]; then
    scope=("$1")
    shift
fi
if (( $# > 1 )) || [[ $# == 1 && "$1" != /* ]]; then
    echo '用法为 bash check.sh [--map-only | --map-tf] [已核实的 Python 绝对路径]' >&2
    exit 2
fi
interpreter=${1:-/usr/bin/python3}
if [[ ! -f "$interpreter" || ! -x "$interpreter" ]]; then
    echo '指定的 Python 解释器不可用' >&2
    exit 1
fi
sha256sum --check --strict SHA256SUMS || exit 1
export PYTHONDONTWRITEBYTECODE=1
unset PYTHONHOME PYTHONPATH
if [[ "${scope[0]:-}" == --map-only ]]; then
    "$interpreter" -I -S -B nanhu-hdu-readonly.pyz selftest || exit 1
    exec "$interpreter" -I -S -B nanhu-hdu-readonly.pyz doctor --map-only
fi
setups=(/opt/ros/jazzy/setup.bash /agibot/software/v0/entry/env/env.sh)
if (( ${#scope[@]} == 0 )); then
    setups+=(/agibot/software/v0/share/ros2_package/aimrt_protocol_ros2_package/share/ros2_plugin_proto/local_setup.bash)
fi
for setup_file in "${setups[@]}"; do
    if [[ ! -r "$setup_file" ]] || ! source "$setup_file"; then
        echo "无法加载 $setup_file，请核对 HDU 配套环境" >&2
        exit 1
    fi
done
export ROS_SUPER_CLIENT=1
"$interpreter" -s -B nanhu-hdu-readonly.pyz selftest || exit 1
exec "$interpreter" -s -B nanhu-hdu-readonly.pyz doctor "${scope[@]}"
