# v1 本机单命令探针

仅在已由测试宿主绑定会话的 AF_UNIX / SOCK_STREAM 连接上运行，不提供按路径登录。每帧为 4 字节大端无符号长度（不含头，1–1048576）及 UTF-8 JSON 对象。拒绝重复键。读一帧限时 5 秒。连接只处理一条命令。

1. 客户端发 `{"kind":"hello","protocol_version":1,"generation":"<当前实例代次>","capabilities":["request_v1"]}`。代次由宿主提供，不是凭据。字段及能力集必须精确匹配。服务端核验独立绑定的有效会话后原样回显协商值，kind 改为 ready。
2. 客户端发送一条 [业务命令](message.schema.json)。命令入口重新检查授权。成功响应 kind=result、protocol_version=1、receipts（原收据数组）、intents（每项为 intent_id、state 和 effect；效果为回执或 null）、restricted（目标请求有至少一个范围限制）。state 是内部 blocked / pending / cancelled / submitted，不能拿来冒充终端效果。
3. 同号冲突返回业务 error。其他协议、授权失败仅回 kind=rejected、protocol_version=1、code（固定分类），关闭连接；无效输入不得写入。丢失回复不能推断未提交，按原请求身份重查。没有事件流、手机直连或产品认证。
