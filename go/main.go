package main

/*
#include <stdlib.h>
*/
import "C"

import (
	"unsafe"

	"coreco/api"
)

// 下面 5 个函数就是两个 .so 的 C-ABI 接口（详见 dist/libcore.h）。
// 两个库的符号表完全一致，上层代码只需换加载的 .so 文件名。

//export Version
func Version() *C.char {
	return C.CString(api.Version())
}

//export Start
func Start(configJSON *C.char) *C.char {
	if configJSON == nil {
		return C.CString(`{"ok":false,"error":"configJSON is NULL"}`)
	}
	return C.CString(api.Start(C.GoString(configJSON)))
}

//export Stop
func Stop() *C.char {
	return C.CString(api.Stop())
}

//export Status
func Status() *C.char {
	return C.CString(api.Status())
}

//export FreeString
func FreeString(s *C.char) {
	if s != nil {
		C.free(unsafe.Pointer(s))
	}
}

func main() {}
