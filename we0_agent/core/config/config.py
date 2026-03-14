"""
配置管理模块

TODO: 完整实现从配置文件加载，目前写死默认值。
"""
class _Experimental:
    continue_loop_on_deny: bool = True


class _Compaction:
    auto: bool = True
    prune: bool = True
    reserved: int | None = None


class Config:
    snapshot: bool = True
    experimental: _Experimental = _Experimental()
    compaction: _Compaction = _Compaction()
    prompt_suggestions = True
    default_agent = "build"
    jina_api_key = "jina_a360d98d34f440b48ac4e8b641198c3dA0Bq__WdIIgRBsObOYiumJ5CDW7Q"
    llm_base_url = "https://aigw-gzgy2.cucloud.cn:8443"
    llm_key = "sk-sp-rgfoS1WNF9O696kE4mqRIwdmp9WEjOwU"