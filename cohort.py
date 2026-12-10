"""Identify the age spotlight from a public creator's original caption."""

import re
from unicodedata import normalize


FEMALE = r'(?:女[学學]生|女大[学學]生|女大(?![学學][院校教师])|女生|女孩|(?:文科|理科|工科)女)'
AGE_NUMBER = r'(?:[0-9]{1,3}|[一二三四五六七八九]?十[一二三四五六七八九]?)'
AGE = re.compile(rf'(?<![0-9])({AGE_NUMBER})\s*(?:周岁|岁)')
AGE_RANGE_SEPARATOR = r'[-–—~～到至]'
SAME_CLAUSE = r'[^。！？!?\n]{0,36}'
OTHER_PERSON_OR_PAST = re.compile(
    r'(?:我家(?:的)?|我的|我|送|陪|带)(?:女儿|闺女|娃|孩子)|'
    r'(?:采访|围观|偶遇|认识|遇见|拍下|我朋友|我室友|我的室友|她今年|她是)|'
    r'(?:不是|并非|假装|冒充)(?:一名|一位|一个|个)?(?:女大学生|女大|女生)|男大学生'
)
AGE_PREFIX = re.compile(r'(?:我(?:今年|刚满|刚过|现在|已经|就是|才|已满)?|本人(?:今年|刚满)?|今年|刚满)\s*$')
AGE_LABEL_PREFIX = re.compile(rf'{FEMALE}\s*[·｜|:：#-]*\s*$')
AGE_LABEL_SUFFIX = re.compile(rf'^\s*[·｜|:：#-]*\s*(?:的\s*)?{FEMALE}')
AGE_CONTEXT_PREFIX = re.compile(
    rf'(?:{AGE_NUMBER}\s*(?:周岁|岁)?\s*{AGE_RANGE_SEPARATOR}|年轻|年长|年幼|大小|'
    r'最多|至少|接近|不到|不足|超过|大约|约|回到|不是|并非|当年|曾经|那年|致|献给|送给)\s*$'
)
AGE_CONTEXT_SUFFIX = re.compile(
    rf'^\s*(?:{AGE_RANGE_SEPARATOR}\s*{AGE_NUMBER}|以下|以上|左右|以内|之间|出头|以前|以后|那年|那会儿|那时候)'
)


def age_number(token):
    if token.isdigit():
        return int(token)
    digits = '一二三四五六七八九'
    tens, units = token.split('十')
    return 10 * (digits.index(tens) + 1 if tens else 1) + (digits.index(units) + 1 if units else 0)


def is_age_18_to_20_female(caption):
    if not isinstance(caption, str):
        return False
    caption = normalize('NFKC', caption)
    if OTHER_PERSON_OR_PAST.search(caption):
        return False

    ages = set()
    for match in AGE.finditer(caption):
        before = caption[:match.start()]
        after = caption[match.end():]
        if AGE_CONTEXT_PREFIX.search(before) or AGE_CONTEXT_SUFFIX.match(after):
            continue
        explicit_label = AGE_LABEL_PREFIX.search(before) or AGE_LABEL_SUFFIX.match(after)
        own_age = AGE_PREFIX.search(before) and (
            re.search(rf'{FEMALE}{SAME_CLAUSE}$', before) or re.match(rf'{SAME_CLAUSE}{FEMALE}', after)
        )
        if explicit_label or own_age:
            ages.add(age_number(match[1]))
    return len(ages) == 1 and 18 <= next(iter(ages)) <= 20
