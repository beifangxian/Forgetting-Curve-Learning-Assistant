import os

# 数据目录固定使用 D 盘（可用 MNEMOSYNE_DATA_DIR 环境变量覆盖）
DEFAULT_DATA_DIR = r'D:\bfx\Mnemosyne_data'


def get_data_dir():
    configured = os.environ.get('MNEMOSYNE_DATA_DIR')
    if configured:
        return os.path.abspath(os.path.expanduser(configured))

    return DEFAULT_DATA_DIR