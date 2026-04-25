#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from typing import Any, Dict, List, Literal, Optional, Union

import httpx

from we0_agent.common.settings.settings import SettingsStore


class BaseJinaClient(httpx.AsyncClient):
    """Jina AI基础异步客户端"""

    def __init__(
            self,
            base_url: str,
            api_key: Optional[str] = None,
            timeout: Optional[int] = 300,
            *args,
            **kwargs,
    ):
        if api_key is None:
            api_key = SettingsStore.current().common.services.jina.api_key.strip() or None
        if api_key is None:
            raise ValueError(
                "Jina API key is required. Pass api_key explicitly or configure common.services.jina.api_key in .we0claw/settings.json."
            )
        self.api_key = api_key

        headers = kwargs.get("headers", {})
        headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
        )
        kwargs["headers"] = headers

        super().__init__(base_url=base_url, timeout=timeout, *args, **kwargs)

    @staticmethod
    def _convert_header_value(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        elif value is None:
            return ""
        else:
            return str(value)


class ReaderClient(BaseJinaClient):
    def __init__(
            self,
            api_key: Optional[str] = None,
            timeout: Optional[int] = 300,
            eu_compliance: bool = False,
            **kwargs,
    ):
        base_url = "https://eu.r.jina.ai" if eu_compliance else "https://r.jina.ai"
        super().__init__(
            base_url=base_url, api_key=api_key, timeout=timeout, **kwargs
        )

    async def read_url(
            self,
            url: str,
            *,
            # 引擎和性能参数
            engine: Optional[Literal["browser", "direct", "cf-browser-rendering"]] = None,
            timeout_seconds: Optional[int] = None,
            token_budget: Optional[int] = None,
            # CSS选择器
            target_selector: Optional[str] = None,
            wait_for_selector: Optional[str] = None,
            remove_selector: Optional[str] = None,
            # 内容提取选项
            with_links_summary: Optional[Union[bool, str]] = None,
            with_images_summary: Optional[Union[bool, str]] = None,
            with_generated_alt: Optional[bool] = None,
            with_iframe: Optional[bool] = None,
            with_shadow_dom: Optional[bool] = None,
            # 输出格式
            return_format: Optional[str] = None,
            retain_images: Optional[str] = None,
            respond_with: Optional[str] = None,
            # 网络和代理
            set_cookie: Optional[str] = None,
            proxy_url: Optional[str] = None,
            proxy: Optional[str] = None,
            # 缓存和跟踪
            no_cache: Optional[bool] = None,
            dnt: Optional[str] = None,
            # GFM和Markdown选项
            no_gfm: Optional[Union[bool, str]] = None,
            md_heading_style: Optional[str] = None,
            md_hr: Optional[str] = None,
            md_bullet_list_marker: Optional[str] = None,
            md_em_delimiter: Optional[str] = None,
            md_strong_delimiter: Optional[str] = None,
            md_link_style: Optional[str] = None,
            md_link_reference_style: Optional[str] = None,
            # 浏览器设置
            locale: Optional[str] = None,
            robots_txt: Optional[str] = None,
            base: Optional[str] = None,
            # 高级选项
            viewport: Optional[Dict[str, int]] = None,
            inject_page_script: Optional[str] = None,
            **kwargs,
    ) -> Dict[str, Any]:
        """
        读取单个URL的内容

        Args:
            url: 要读取的URL
            engine: 引擎类型 ('browser', 'direct', 'cf-browser-rendering')
            timeout_seconds: 超时时间（秒）
            token_budget: 令牌预算限制
            target_selector: CSS选择器，用于指定目标元素
            wait_for_selector: CSS选择器，等待特定元素出现
            remove_selector: CSS选择器，移除指定元素
            with_links_summary: 链接摘要 (True/False/'all')
            with_images_summary: 图片摘要 (True/False/'all')
            with_generated_alt: 是否为图片生成alt文本
            with_iframe: 是否包含iframe内容
            with_shadow_dom: 是否提取Shadow DOM内容
            return_format: 返回格式 ('markdown', 'html', 'text', 'screenshot', 'pageshot')
            retain_images: 图片保留设置 ('none'移除所有图片)
            respond_with: 使用特定模型 ('readerlm-v2')
            set_cookie: 自定义cookie设置
            proxy_url: 代理URL
            proxy: 国家代码代理 ('auto', 'none', 或国家代码)
            no_cache: 是否绕过缓存
            dnt: 不跟踪设置 ('1')
            no_gfm: 禁用GFM特性 (True/False/'table')
            md_heading_style: Markdown标题样式 ('atx')
            md_hr: Markdown水平线格式 (默认'***')
            md_bullet_list_marker: Markdown项目列表标记 ('*', '-', '+')
            md_em_delimiter: Markdown强调分隔符 ('_', '*')
            md_strong_delimiter: Markdown粗体分隔符 ('**', '__')
            md_link_style: Markdown链接样式 ('referenced', 'discarded')
            md_link_reference_style: Markdown参考链接格式 ('collapse', 'shortcut')
            locale: 浏览器locale
            robots_txt: robots.txt用户代理
            base: 重定向设置 ('final')
            viewport: 视口配置 {'width': int, 'height': int}
            inject_page_script: 预处理JavaScript代码

        Returns:
            解析后的内容字典
        """
        headers: Dict[str, Any] = {}

        # 设置可选的headers
        if engine:
            headers["X-Engine"] = engine
        if timeout_seconds:
            headers["X-Timeout"] = self._convert_header_value(timeout_seconds)
        if target_selector:
            headers["X-Target-Selector"] = target_selector
        if wait_for_selector:
            headers["X-Wait-For-Selector"] = wait_for_selector
        if remove_selector:
            headers["X-Remove-Selector"] = remove_selector

        # 处理链接和图片摘要参数
        if with_links_summary is not None:
            headers["X-With-Links-Summary"] = self._convert_header_value(with_links_summary)
        if with_images_summary is not None:
            headers["X-With-Images-Summary"] = self._convert_header_value(with_images_summary)
        if with_generated_alt:
            headers["X-With-Generated-Alt"] = self._convert_header_value(with_generated_alt)
        if no_cache:
            headers["X-No-Cache"] = self._convert_header_value(no_cache)
        if with_iframe:
            headers["X-With-Iframe"] = self._convert_header_value(with_iframe)
        if with_shadow_dom:
            headers["X-With-Shadow-Dom"] = self._convert_header_value(with_shadow_dom)
        if return_format:
            headers["X-Return-Format"] = return_format
        if token_budget:
            headers["X-Token-Budget"] = self._convert_header_value(token_budget)
        if retain_images:
            headers["X-Retain-Images"] = retain_images
        if respond_with:
            headers["X-Respond-With"] = respond_with
        if set_cookie:
            headers["X-Set-Cookie"] = set_cookie
        if proxy_url:
            headers["X-Proxy-Url"] = proxy_url
        if proxy:
            headers["X-Proxy"] = proxy
        if dnt:
            headers["DNT"] = dnt

        # GFM和Markdown相关headers
        if no_gfm:
            headers["X-No-Gfm"] = no_gfm

        if md_heading_style:
            headers["X-Md-Heading-Style"] = md_heading_style
        if md_hr:
            headers["X-Md-Hr"] = md_hr
        if md_bullet_list_marker:
            headers["X-Md-Bullet-List-Marker"] = md_bullet_list_marker
        if md_em_delimiter:
            headers["X-Md-Em-Delimiter"] = md_em_delimiter
        if md_strong_delimiter:
            headers["X-Md-Strong-Delimiter"] = md_strong_delimiter
        if md_link_style:
            headers["X-Md-Link-Style"] = md_link_style
        if md_link_reference_style:
            headers["X-Md-Link-Reference-Style"] = md_link_reference_style

        if locale:
            headers["X-Locale"] = locale
        if robots_txt:
            headers["X-Robots-Txt"] = robots_txt
        if base:
            headers["X-Base"] = base

        # 构建请求体
        data: Dict[str, Any] = {"url": url}
        if viewport:
            data["viewport"] = viewport
        if inject_page_script:
            data["injectPageScript"] = inject_page_script

        response = await self.post("/", json=data, headers=headers, **kwargs)
        response.raise_for_status()
        return response.json()


class SearchClient(BaseJinaClient):
    """Jina Search API客户端 (s.jina.ai)"""

    def __init__(
            self,
            api_key: Optional[str] = None,
            timeout: Optional[int] = 300,
            eu_compliance: bool = False,
            **kwargs,
    ):
        base_url = "https://eu.s.jina.ai" if eu_compliance else "https://s.jina.ai"
        super().__init__(
            base_url=base_url, api_key=api_key, timeout=timeout, **kwargs
        )

    async def search(
            self,
            query: str,
            *,
            # 搜索参数
            gl: Optional[str] = None,
            location: Optional[str] = None,
            hl: Optional[str] = None,
            num: Optional[int] = None,
            page: Optional[int] = None,
            # 站点限制
            site: Optional[Union[str, List[str]]] = None,
            # 内容选项
            with_links_summary: Optional[Union[bool, str]] = None,
            with_images_summary: Optional[Union[bool, str]] = None,
            retain_images: Optional[str] = None,
            with_generated_alt: Optional[bool] = None,
            with_favicon: Optional[bool] = None,
            with_favicons: Optional[bool] = None,
            # 响应控制
            respond_with: Optional[str] = None,
            return_format: Optional[str] = None,
            engine: Optional[str] = None,
            # 网络选项
            no_cache: Optional[bool] = None,
            timeout_seconds: Optional[int] = None,
            set_cookie: Optional[str] = None,
            proxy_url: Optional[str] = None,
            locale: Optional[str] = None,
            **kwargs,
    ) -> Dict[str, Any]:
        """
        搜索网络内容

        Args:
            query: 搜索查询
            gl: 国家代码（两字母）
            location: 搜索起始位置（推荐使用城市级别）
            hl: 语言代码（两字母）
            num: 最大返回结果数
            page: 结果偏移量（用于分页）
            site: 限制搜索的站点（单个站点或站点列表）
            with_links_summary: 链接摘要 (True/False/'all')
            with_images_summary: 图片摘要 (True/False/'all')
            retain_images: 图片保留设置 ('none'移除所有图片)
            with_generated_alt: 是否为无alt标签的图片生成标题
            with_favicon: 是否在响应中包含网站favicon
            with_favicons: 是否获取SERP中每个URL的favicon
            respond_with: 特殊响应模式 ('no-content'排除页面内容)
            return_format: 返回格式 ('markdown', 'html', 'text', 'screenshot', 'pageshot')
            engine: 引擎类型 ('browser', 'direct')
            no_cache: 是否绕过缓存获取实时数据
            timeout_seconds: 超时时间（秒）
            set_cookie: 自定义cookie设置
            proxy_url: 代理URL
            locale: 浏览器locale

        Returns:
            搜索结果字典
        """
        headers: Dict[str, Any] = {}

        # 设置可选的headers
        if site:
            if isinstance(site, str):
                headers["X-Site"] = site
            elif isinstance(site, list):
                # 如果是列表，取第一个站点（API限制）
                headers["X-Site"] = site[0]

        # 处理链接和图片摘要参数
        if with_links_summary is not None:
            headers["X-With-Links-Summary"] = self._convert_header_value(with_links_summary)
        if with_images_summary is not None:
            headers["X-With-Images-Summary"] = self._convert_header_value(with_images_summary)
        if retain_images:
            headers["X-Retain-Images"] = retain_images
        if no_cache:
            headers["X-No-Cache"] = self._convert_header_value(no_cache)
        if with_generated_alt:
            headers["X-With-Generated-Alt"] = self._convert_header_value(with_generated_alt)
        if respond_with:
            headers["X-Respond-With"] = respond_with
        if with_favicon:
            headers["X-With-Favicon"] = self._convert_header_value(with_favicon)
        if with_favicons:
            headers["X-With-Favicons"] = self._convert_header_value(with_favicons)
        if return_format:
            headers["X-Return-Format"] = return_format
        if engine:
            headers["X-Engine"] = engine
        if timeout_seconds:
            headers["X-Timeout"] = self._convert_header_value(timeout_seconds)
        if set_cookie:
            headers["X-Set-Cookie"] = set_cookie
        if proxy_url:
            headers["X-Proxy-Url"] = proxy_url
        if locale:
            headers["X-Locale"] = locale

        # 构建请求体
        data: Dict[str, Any] = {"q": query}
        if gl:
            data["gl"] = gl
        if location:
            data["location"] = location
        if hl:
            data["hl"] = hl
        if num:
            data["num"] = self._convert_header_value(num)
        if page:
            data["page"] = self._convert_header_value(page)

        response = await self.post("/", json=data, headers=headers, **kwargs)
        response.raise_for_status()
        return response.json()


class JinaAsyncClient:
    """Jina AI统一异步客户端，管理Reader和Search子客户端"""

    def __init__(
            self,
            api_key: Optional[str] = None,
            timeout: Optional[int] = 300,
            eu_compliance: bool = False,
    ):
        """
        初始化Jina异步客户端

        Args:
            api_key: Jina API密钥，如果未提供将从 settings.json 的 common.services.jina.api_key 读取
            timeout: 请求超时时间（秒）
            eu_compliance: 是否使用EU合规端点（GDPR合规）
        """
        self._api_key = api_key
        self._timeout = timeout
        self._eu_compliance = eu_compliance

        self._reader_client = None
        self._search_client = None

    @property
    def read(self) -> ReaderClient:
        if self._reader_client is None:
            self._reader_client = ReaderClient(
                api_key=self._api_key,
                timeout=self._timeout,
                eu_compliance=self._eu_compliance,
            )
        return self._reader_client

    @property
    def search(self) -> SearchClient:
        if self._search_client is None:
            self._search_client = SearchClient(
                api_key=self._api_key,
                timeout=self._timeout,
                eu_compliance=self._eu_compliance,
            )
        return self._search_client

    async def close(self):
        if self._reader_client:
            await self._reader_client.aclose()
        if self._search_client:
            await self._search_client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()


if __name__ == '__main__':
    import asyncio
    import time


    async def main():
        start_time = time.time()
        async with JinaAsyncClient(api_key=SettingsStore.current().common.services.jina.api_key) as client:
            response = await client.search.search(
                query="jina",
                num=5,
                with_links_summary=True,
                with_images_summary=False,
                return_format="markdown",
                no_cache=True,
            )
            print(time.time() - start_time)
            print(response)
            response = await client.read.read_url(url="https://jina.ai/")
            print(response)


    asyncio.run(main())
