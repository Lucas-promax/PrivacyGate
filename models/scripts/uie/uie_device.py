"""Device selection shared by the UIE inference examples."""
import sys

import paddle


# 根据设备参数和运行环境选择 UIE 推理设备。
def select_device(requested):
    if requested == "cpu":
        paddle.set_device("cpu")
        return "cpu"
    try:
        if not paddle.is_compiled_with_cuda() or paddle.device.cuda.device_count() < 1:
            raise RuntimeError("No accessible CUDA device")
        paddle.set_device("gpu:0")
        # Exercise CUDA, cuBLAS and cuDNN before loading a large model.
        with paddle.no_grad():
            matrix = paddle.ones([2, 2])
            paddle.matmul(matrix, matrix).numpy()
            image = paddle.ones([1, 1, 4, 4])
            kernel = paddle.ones([1, 1, 3, 3])
            paddle.nn.functional.conv2d(image, kernel).numpy()
        return "gpu:0"
    except (RuntimeError, OSError, ValueError) as exc:
        # 只有自动选择设备时才回退到 CPU，显式指定 GPU 时保留错误。
        if requested != "auto":
            raise
        print(f"GPU startup check failed; using CPU: {exc}", file=sys.stderr)
        paddle.set_device("cpu")
        return "cpu"
