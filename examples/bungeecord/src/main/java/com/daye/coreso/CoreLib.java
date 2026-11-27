package com.daye.coreso;

import com.sun.jna.Library;
import com.sun.jna.Pointer;

/**
 * core-so 的 JNA 映射（libsingbox / libxray）。
 * 两个 .so 导出完全相同的符号，所以这一个接口既能绑 sing-box 也能绑 xray。
 *
 * 返回值为 char*（JSON 字符串），必须在读完内容后调用 FreeString() 释放，
 * 否则每次调用都会泄漏一块 C 字符串。
 */
public interface CoreLib extends Library {

    Pointer Version();

    Pointer Start(String configJson);

    Pointer Stop();

    Pointer Status();

    void FreeString(Pointer s);
}
