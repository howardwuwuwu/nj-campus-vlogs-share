"""Classify the cohort explicitly described in an original video caption."""

import re
from unicodedata import normalize


FIRST_YEAR = r'(?:大[一1](?![点口些串片批堆波]|[0-9])|(?:大学|本科)[一1]年级)'
SECOND_YEAR = r'(?:大[二2](?![0-9])|(?:大学|本科)[二2]年级)'
FEMALE = r'(?:女[学學]生|女大[学學]生|女大(?![学學][院校教师])|女生|女孩|(?:文科|理科|工科)女)'
AGE_NUMBER = r'(?:[0-9]{1,3}|[一二三四五六七八九]?十[一二三四五六七八九]?)'
AGE = re.compile(rf'(?<![0-9])({AGE_NUMBER})\s*(?:周岁|岁)')
AGE_RANGE_SEPARATOR = r'[-–—~～到至]'
SAME_CLAUSE = r'[^。！？!?\n]{0,36}'
EXCLUDED_YEAR = re.compile(
    r'大[三四五六3456]|(?:大学|本科)[三四五六3456]年级|高中生|高[一二三]|'
    r'研[零一二三四五0-5]|研究生|讀研|读研|女研|硕[士一二三]|博士|本科毕业|大学毕业'
)
OTHER_PERSON_OR_PAST = re.compile(
    r'(?:我家(?:的)?|我的|我|送|陪|带)(?:女儿|闺女|娃|孩子)|'
    r'(?:当年|回忆|回看|曾经|还记得)(?:我|自己)?(?:的)?大[一二12]|'
    r'大[一二12](?:的)?(?:那年|那会儿|那时候)|(?:准|即将升入|明年上)大[一二12]|'
    r'(?:给|致|写给|送给|献给)(?:即将成为)?大[一二12](?:的)?(?:新生|女生|女大)|'
    r'(?:不是|并非|假装|冒充)(?:一名|一位|一个|个)?(?:大[一二12]|女大学生|女大|女生)|'
    r'男大学生|男生|(?:采访|围观|偶遇)(?:了)?(?:一位|一名|一个)?(?:大[一二12]|女大学生)'
)
AGE_PREFIX = re.compile(r'(?:我(?:今年|刚满|刚过|现在|已经|就是|才|已满)?|本人(?:今年|刚满)?|今年|刚满)\s*$')
AGE_LABEL_PREFIX = re.compile(rf'{FEMALE}\s*[·｜|:：#-]*\s*$')
AGE_LABEL_SUFFIX = re.compile(rf'^\s*[·｜|:：#-]*\s*(?:的\s*)?{FEMALE}')
AGE_CONTEXT_PREFIX = re.compile(
    rf'(?:{AGE_NUMBER}\s*(?:周岁|岁)?\s*{AGE_RANGE_SEPARATOR}|年轻|年长|年幼|大小|'
    r'最多|至少|接近|不到|不足|超过|大约|约|回到|不是|并非)\s*$'
)
AGE_CONTEXT_SUFFIX = re.compile(rf'^\s*(?:{AGE_RANGE_SEPARATOR}\s*{AGE_NUMBER}|以下|以上|左右|以内|之间|出头|以前|以后)')


def age_number(token):
    if token.isdigit():
        return int(token)
    digits = '一二三四五六七八九'
    tens, units = token.split('十')
    return 10 * (digits.index(tens) + 1 if tens else 1) + (digits.index(units) + 1 if units else 0)


def explicit_ages(caption):
    ages = set()
    for match in AGE.finditer(caption):
        before = caption[:match.start()]
        after = caption[match.end():]
        if AGE_CONTEXT_PREFIX.search(before) or AGE_CONTEXT_SUFFIX.match(after):
            continue
        if AGE_PREFIX.search(before) or AGE_LABEL_PREFIX.search(before) or AGE_LABEL_SUFFIX.match(after):
            ages.add(age_number(match[1]))
    return ages


def classify(caption):
    if not isinstance(caption, str):
        return None
    caption = normalize('NFKC', caption)
    if EXCLUDED_YEAR.search(caption) or OTHER_PERSON_OR_PAST.search(caption):
        return None

    ages = explicit_ages(caption)
    if len(ages) > 1 or any(not 18 <= age <= 20 for age in ages):
        return None
    if re.search(FIRST_YEAR, caption) and re.search(SECOND_YEAR, caption):
        return None
    for year, label in ((FIRST_YEAR, 'year-1'), (SECOND_YEAR, 'year-2')):
        if re.search(rf'{year}{SAME_CLAUSE}{FEMALE}|{FEMALE}{SAME_CLAUSE}{year}', caption):
            return label
    if ages and re.search(FEMALE, caption):
        return 'age-18-20'
    return None
