#!/usr/bin/env bash
# 下载并校验固定版本的 llama.cpp 与 CUDA 运行库，安装到项目运行时目录。
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
release=b12774
cuda_version=12.8
server_name="llama-$release-bin-ubuntu-cuda-$cuda_version-x64.tar.gz"
cuda_name="cudart-llama-$release-bin-ubuntu-cuda-$cuda_version-x64.tar.gz"
release_url="https://github.com/ggml-org/llama.cpp/releases/download/$release"
download_dir="$project_dir/.cache/llama.cpp/$release/downloads"
runtime_dir="$project_dir/runtimes/llama.cpp"

if [[ "$(uname -s):$(uname -m)" != Linux:x86_64 ]]; then
    printf 'This installer requires Linux x86-64 or WSL x86-64.\n' >&2
    exit 1
fi

mkdir -p -- "$project_dir/runtimes"
exec 9>"$project_dir/runtimes/.llama.cpp.install.lock"
# 同一时间只允许一个安装进程检查和写入运行时目录。
flock 9

if [[ -e "$runtime_dir" || -L "$runtime_dir" ]]; then
    if [[ -x "$runtime_dir/bin/llama-server" && -f "$runtime_dir/cuda/libcudart.so.12" &&
          -f "$runtime_dir/cuda/libcublas.so.12" && -f "$runtime_dir/cuda/libcublasLt.so.12" &&
          -f "$runtime_dir/release" && "$(<"$runtime_dir/release")" == "$release cuda-$cuda_version" ]]; then
        printf 'llama.cpp %s already installed at %s\n' "$release" "$runtime_dir"
        exit 0
    fi
    printf 'Move the existing installation at %s aside before reinstalling.\n' "$runtime_dir" >&2
    exit 1
fi

# 接收文件路径和预期 SHA-256 值，返回校验命令的退出状态。
verify() {
    printf '%s  %s\n' "$2" "$1" | sha256sum --check --status
}

# 接收归档文件名和校验值，支持续传并在校验成功后保存到下载目录。
download_archive() {
    local name=$1 checksum=$2 archive partial
    archive="$download_dir/$name"
    partial="$archive.part"
    if [[ -f "$archive" ]] && verify "$archive" "$checksum"; then
        return
    fi
    if [[ ! -f "$partial" ]] || ! verify "$partial" "$checksum"; then
        curl --fail --location --retry 3 --connect-timeout 30 \
            --continue-at - --output "$partial" "$release_url/$name"
    fi
    if ! verify "$partial" "$checksum"; then
        printf 'SHA-256 mismatch for %s. Remove the partial file and retry.\n' "$partial" >&2
        return 1
    fi
    mv -- "$partial" "$archive"
}

mkdir -p -- "$download_dir"
download_archive "$server_name" 0b21de91989e04e7cca05a320b1c075046ce427b59256ba51038df61e52bd5fe
download_archive "$cuda_name" b8fd3ce0bf1a3f437bcd2b2df81e635828d58f3c9f0606faddbe813d56589590

# 在目标目录旁完成解压，全部成功后再整体移入安装位置。
staging=$(mktemp -d "$project_dir/runtimes/.llama.cpp.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
mkdir -- "$staging/bin" "$staging/cuda"
tar -xzf "$download_dir/$server_name" -C "$staging/bin" --strip-components=1
tar -xzf "$download_dir/$cuda_name" -C "$staging/cuda" --strip-components=1
printf '%s cuda-%s\n' "$release" "$cuda_version" > "$staging/release"
mv -T -- "$staging" "$runtime_dir"
printf 'Installed llama.cpp %s at %s\n' "$release" "$runtime_dir"
