"""智能字符串替换策略"""
import re
from typing import Generator, Callable

# 类型定义
Replacer = Callable[[str, str], Generator[str, None, None]]

# 相似度阈值
SINGLE_CANDIDATE_SIMILARITY_THRESHOLD = 0.0
MULTIPLE_CANDIDATES_SIMILARITY_THRESHOLD = 0.3


def levenshtein(a: str, b: str) -> int:
    """
    Levenshtein 距离算法实现
    计算两个字符串之间的编辑距离
    """
    # 处理空字符串
    if a == "" or b == "":
        return max(len(a), len(b))

    # 创建矩阵
    matrix = []
    for i in range(len(a) + 1):
        row = []
        for j in range(len(b) + 1):
            if i == 0:
                row.append(j)
            elif j == 0:
                row.append(i)
            else:
                row.append(0)
        matrix.append(row)

    # 填充矩阵
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            matrix[i][j] = min(
                matrix[i - 1][j] + 1,  # 删除
                matrix[i][j - 1] + 1,  # 插入
                matrix[i - 1][j - 1] + cost  # 替换
            )

    return matrix[len(a)][len(b)]


def simple_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    SimpleReplacer - 直接返回 find 字符串
    """
    yield find


def line_trimmed_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    LineTrimmedReplacer - 按行 trim 后进行匹配
    """
    original_lines = content.split("\n")
    search_lines = find.split("\n")

    # 移除末尾空行
    if search_lines and search_lines[-1] == "":
        search_lines.pop()

    # 在原始内容中查找匹配的块
    for i in range(len(original_lines) - len(search_lines) + 1):
        matches = True

        for j in range(len(search_lines)):
            original_trimmed = original_lines[i + j].strip()
            search_trimmed = search_lines[j].strip()

            if original_trimmed != search_trimmed:
                matches = False
                break

        if matches:
            # 计算匹配块的起始和结束索引
            match_start_index = 0
            for k in range(i):
                match_start_index += len(original_lines[k]) + 1

            match_end_index = match_start_index
            for k in range(len(search_lines)):
                match_end_index += len(original_lines[i + k])
                if k < len(search_lines) - 1:
                    match_end_index += 1  # 添加换行符，除了最后一行

            yield content[match_start_index:match_end_index]


def block_anchor_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    BlockAnchorReplacer - 使用首尾锚点 + 相似度匹配
    """
    original_lines = content.split("\n")
    search_lines = find.split("\n")

    # 需要至少 3 行才有意义
    if len(search_lines) < 3:
        return

    # 移除末尾空行
    if search_lines and search_lines[-1] == "":
        search_lines.pop()

    first_line_search = search_lines[0].strip()
    last_line_search = search_lines[-1].strip()
    search_block_size = len(search_lines)

    # 收集所有匹配首尾锚点的候选位置
    candidates = []
    for i in range(len(original_lines)):
        if original_lines[i].strip() != first_line_search:
            continue

        # 查找匹配的尾行
        for j in range(i + 2, len(original_lines)):
            if original_lines[j].strip() == last_line_search:
                candidates.append({"start_line": i, "end_line": j})
                break  # 只匹配第一个出现的尾行

    # 没有候选，直接返回
    if len(candidates) == 0:
        return

    # 处理单个候选（使用宽松阈值）
    if len(candidates) == 1:
        candidate = candidates[0]
        start_line = candidate["start_line"]
        end_line = candidate["end_line"]
        actual_block_size = end_line - start_line + 1

        similarity = 0.0
        lines_to_check = min(search_block_size - 2, actual_block_size - 2)  # 只检查中间行

        if lines_to_check > 0:
            for j in range(1, min(search_block_size - 1, actual_block_size - 1)):
                original_line = original_lines[start_line + j].strip()
                search_line = search_lines[j].strip()
                max_len = max(len(original_line), len(search_line))
                if max_len == 0:
                    continue
                distance = levenshtein(original_line, search_line)
                similarity += (1 - distance / max_len) / lines_to_check

                # 提前退出当达到阈值时
                if similarity >= SINGLE_CANDIDATE_SIMILARITY_THRESHOLD:
                    break
        else:
            # 没有中间行可比较，基于锚点接受
            similarity = 1.0

        if similarity >= SINGLE_CANDIDATE_SIMILARITY_THRESHOLD:
            match_start_index = 0
            for k in range(start_line):
                match_start_index += len(original_lines[k]) + 1
            match_end_index = match_start_index
            for k in range(start_line, end_line + 1):
                match_end_index += len(original_lines[k])
                if k < end_line:
                    match_end_index += 1  # 添加换行符，除了最后一行
            yield content[match_start_index:match_end_index]
        return

    # 计算多个候选的相似度
    best_match = None
    max_similarity = -1.0

    for candidate in candidates:
        start_line = candidate["start_line"]
        end_line = candidate["end_line"]
        actual_block_size = end_line - start_line + 1

        similarity = 0.0
        lines_to_check = min(search_block_size - 2, actual_block_size - 2)

        if lines_to_check > 0:
            for j in range(1, min(search_block_size - 1, actual_block_size - 1)):
                original_line = original_lines[start_line + j].strip()
                search_line = search_lines[j].strip()
                max_len = max(len(original_line), len(search_line))
                if max_len == 0:
                    continue
                distance = levenshtein(original_line, search_line)
                similarity += 1 - distance / max_len
            similarity /= lines_to_check  # 平均相似度
        else:
            # 没有中间行可比较，基于锚点接受
            similarity = 1.0

        if similarity > max_similarity:
            max_similarity = similarity
            best_match = candidate

    # 阈值判断
    if max_similarity >= MULTIPLE_CANDIDATES_SIMILARITY_THRESHOLD and best_match:
        start_line = best_match["start_line"]
        end_line = best_match["end_line"]
        match_start_index = 0
        for k in range(start_line):
            match_start_index += len(original_lines[k]) + 1
        match_end_index = match_start_index
        for k in range(start_line, end_line + 1):
            match_end_index += len(original_lines[k])
            if k < end_line:
                match_end_index += 1
        yield content[match_start_index:match_end_index]


def whitespace_normalized_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    WhitespaceNormalizedReplacer - 规范化空白符后匹配
    """

    def normalize_whitespace(text: str) -> str:
        return re.sub(r'\s+', ' ', text).strip()

    normalized_find = normalize_whitespace(find)

    # 处理单行匹配
    lines = content.split("\n")
    for line in lines:
        if normalize_whitespace(line) == normalized_find:
            yield line
        else:
            # 只在整行不匹配时检查子串匹配
            normalized_line = normalize_whitespace(line)
            if normalized_find in normalized_line:
                # 在原始行中找到匹配的实际子串
                words = find.strip().split()
                if words:
                    # 转义特殊字符并构建模式
                    pattern = r'\s+'.join(re.escape(word) for word in words)
                    try:
                        match = re.search(pattern, line)
                        if match:
                            yield match.group(0)
                    except re.error:
                        # 无效的正则表达式模式，跳过
                        pass

    # 处理多行匹配
    find_lines = find.split("\n")
    if len(find_lines) > 1:
        for i in range(len(lines) - len(find_lines) + 1):
            block = lines[i:i + len(find_lines)]
            if normalize_whitespace("\n".join(block)) == normalized_find:
                yield "\n".join(block)


def indentation_flexible_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    IndentationFlexibleReplacer - 忽略缩进差异匹配
    """

    def remove_indentation(text: str) -> str:
        lines = text.split("\n")
        non_empty_lines = [line for line in lines if line.strip()]
        if not non_empty_lines:
            return text

        min_indent = min(
            len(match.group(1)) if (match := re.match(r'^(\s*)', line)) else 0
            for line in non_empty_lines
        )

        return "\n".join(
            line if not line.strip() else line[min_indent:]
            for line in lines
        )

    normalized_find = remove_indentation(find)
    content_lines = content.split("\n")
    find_lines = find.split("\n")

    for i in range(len(content_lines) - len(find_lines) + 1):
        block = "\n".join(content_lines[i:i + len(find_lines)])
        if remove_indentation(block) == normalized_find:
            yield block


def escape_normalized_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    EscapeNormalizedReplacer - 规范化转义字符后匹配
    """

    def unescape_string(s: str) -> str:
        def replace_escape(match):
            captured = match.group(1)
            escape_map = {
                'n': '\n',
                't': '\t',
                'r': '\r',
                "'": "'",
                '"': '"',
                '`': '`',
                '\\': '\\',
                '\n': '\n',
                '$': '$'
            }
            result = escape_map.get(captured)
            return result if result is not None else match.group(0)

        return re.sub(r'\\[ntr\'\"`\\\n$]', replace_escape, s)

    unescaped_find = unescape_string(find)

    # 尝试直接匹配未转义的字符串
    if unescaped_find in content:
        yield unescaped_find

    # 同时尝试在内容中查找转义版本
    lines = content.split("\n")
    find_lines = unescaped_find.split("\n")

    for i in range(len(lines) - len(find_lines) + 1):
        block = "\n".join(lines[i:i + len(find_lines)])
        unescaped_block = unescape_string(block)

        if unescaped_block == unescaped_find:
            yield block


def trimmed_boundary_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    TrimmedBoundaryReplacer - trim 边界空白后匹配
    """
    trimmed_find = find.strip()

    # 如果已经是 trim 过的，没必要尝试
    if trimmed_find == find:
        return

    # 尝试查找 trim 后的版本
    if trimmed_find in content:
        yield trimmed_find

    # 同时尝试查找 trim 后内容匹配的块
    lines = content.split("\n")
    find_lines = find.split("\n")

    for i in range(len(lines) - len(find_lines) + 1):
        block = "\n".join(lines[i:i + len(find_lines)])

        if block.strip() == trimmed_find:
            yield block


def context_aware_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    ContextAwareReplacer - 上下文感知匹配
    """
    find_lines = find.split("\n")

    # 需要至少 3 行才有意义的上下文
    if len(find_lines) < 3:
        return

    # 移除末尾空行
    if find_lines and find_lines[-1] == "":
        find_lines.pop()

    content_lines = content.split("\n")

    # 提取首尾行作为上下文锚点
    first_line = find_lines[0].strip()
    last_line = find_lines[-1].strip()

    # 查找以上下文锚点开始和结束的块
    for i in range(len(content_lines)):
        if content_lines[i].strip() != first_line:
            continue

        # 查找匹配的尾行
        for j in range(i + 2, len(content_lines)):
            if content_lines[j].strip() == last_line:
                # 找到潜在的上下文块
                block_lines = content_lines[i:j + 1]
                block = "\n".join(block_lines)

                # 检查中间内容是否有合理的相似度
                # （简单启发式：至少 50% 的非空行在 trim 后应该匹配）
                if len(block_lines) == len(find_lines):
                    matching_lines = 0
                    total_non_empty_lines = 0

                    for k in range(1, len(block_lines) - 1):
                        block_line = block_lines[k].strip()
                        find_line = find_lines[k].strip()

                        if block_line or find_line:
                            total_non_empty_lines += 1
                            if block_line == find_line:
                                matching_lines += 1

                    if total_non_empty_lines == 0 or matching_lines / total_non_empty_lines >= 0.5:
                        yield block
                        break  # 只匹配第一个出现
                break


def multi_occurrence_replacer(content: str, find: str) -> Generator[str, None, None]:
    """
    MultiOccurrenceReplacer - 处理多次出现的情况
    这个 replacer 产生所有精确匹配，允许 replace 函数根据 replaceAll 参数处理多次出现
    """
    start_index = 0

    while True:
        index = content.find(find, start_index)
        if index == -1:
            break

        yield find
        start_index = index + len(find)


def replace(content: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
    """
    智能字符串替换函数
    使用多种策略尝试查找和替换字符串

    Args:
        content: 要搜索的内容
        old_string: 要查找的字符串
        new_string: 替换后的字符串
        replace_all: 是否替换所有出现

    Returns:
        替换后的内容

    Raises:
        ValueError: 当 old_string 和 new_string 相同，或找不到匹配，或找到多个匹配时
    """
    if old_string == new_string:
        raise ValueError("oldString and newString must be different")

    not_found = True

    # 按顺序尝试所有 replacer
    replacers = [
        simple_replacer,
        line_trimmed_replacer,
        block_anchor_replacer,
        whitespace_normalized_replacer,
        indentation_flexible_replacer,
        escape_normalized_replacer,
        trimmed_boundary_replacer,
        context_aware_replacer,
        multi_occurrence_replacer,
    ]

    for replacer in replacers:
        for search in replacer(content, old_string):
            index = content.find(search)
            if index == -1:
                continue
            not_found = False
            if replace_all:
                return content.replace(search, new_string)
            last_index = content.rfind(search)
            if index != last_index:
                continue
            return content[:index] + new_string + content[index + len(search):]

    if not_found:
        raise ValueError("oldString not found in content")
    raise ValueError(
        "Found multiple matches for oldString. Provide more surrounding lines in oldString to identify the correct match."
    )
