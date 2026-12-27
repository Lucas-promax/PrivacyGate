"""Read candidates from Ubuntu's libpinyin 2.8 (the IBus intelligent Pinyin engine)."""
import ctypes as c
from pathlib import Path
import sysconfig

DATA = Path("/usr/lib") / (sysconfig.get_config_var("MULTIARCH") or "") / "libpinyin/data"
# libpinyin's pinyin_custom2.h and pinyin.h
INCOMPLETE_AND_RESPLIT = (1 << 3) | (1 << 7) | (1 << 8)
PHRASE_LENGTH_AND_FREQUENCY = 0x2 | 0x4 | 0x10


class SmartPinyin:
    # 加载系统拼音词库，绑定原生接口并创建输入实例。
    def __init__(self):
        if not (DATA / "table.conf").is_file():
            raise OSError("Missing libpinyin dictionaries")
        lib = self.lib = c.CDLL("libpinyin.so.15")
        ptr, uint, string = c.c_void_p, c.c_uint, c.c_char_p

        # 声明原生函数的参数和返回类型。
        def bind(name, result, *args):
            fn = getattr(lib, "pinyin_" + name)
            fn.argtypes, fn.restype = args, result

        bind("init", ptr, string, string)
        bind("set_options", c.c_bool, ptr, uint)
        bind("alloc_instance", ptr, ptr)
        bind("reset", c.c_bool, ptr)
        bind("parse_more_full_pinyins", c.c_size_t, ptr, string)
        bind("guess_sentence", c.c_bool, ptr)
        bind("guess_candidates", c.c_bool, ptr, c.c_size_t, uint)
        bind("get_n_candidate", c.c_bool, ptr, c.POINTER(uint))
        bind("get_candidate", c.c_bool, ptr, uint, c.POINTER(ptr))
        bind("get_candidate_string", c.c_bool, ptr, ptr, c.POINTER(string))
        bind("choose_candidate", c.c_int, ptr, c.c_size_t, ptr)
        bind("free_instance", None, ptr)
        bind("fini", None, ptr)
        self.context = lib.pinyin_init(bytes(DATA), None)
        if not self.context:
            raise OSError("Cannot open libpinyin dictionaries")
        lib.pinyin_set_options(self.context, INCOMPLETE_AND_RESPLIT)
        self.instance = lib.pinyin_alloc_instance(self.context)
        if not self.instance:
            lib.pinyin_fini(self.context)
            raise OSError("Cannot create libpinyin instance")

    # 释放拼音实例和词库上下文。
    def close(self):
        if self.instance:
            self.lib.pinyin_free_instance(self.instance)
            self.lib.pinyin_fini(self.context)
            self.instance = None

    # 解析拼音并按词频和词长生成候选，保留选词需要的原生指针。
    def candidates(self, text):
        lib, instance = self.lib, self.instance
        lib.pinyin_reset(instance)
        self.words = {}
        parsed = lib.pinyin_parse_more_full_pinyins(instance, text.encode("ascii"))
        if not parsed or not lib.pinyin_guess_sentence(instance):
            return []
        lib.pinyin_guess_candidates(instance, 0, PHRASE_LENGTH_AND_FREQUENCY)
        count = c.c_uint()
        lib.pinyin_get_n_candidate(instance, c.byref(count))
        for index in range(min(count.value, 160)):
            candidate, value = c.c_void_p(), c.c_char_p()
            if (lib.pinyin_get_candidate(instance, index, c.byref(candidate))
                    and lib.pinyin_get_candidate_string(instance, candidate, c.byref(value)) and value.value):
                # 同一个词可能有多个候选，保留排序最靠前的指针供选词时使用。
                self.words.setdefault(value.value.decode(), candidate)
        return list(self.words)

    # 提交候选词并返回消耗的拼音长度。
    def choose(self, word):
        # Pointers are valid only until the next reset or lookup.
        return self.lib.pinyin_choose_candidate(self.instance, 0, self.words[word])
