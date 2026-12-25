import argparse
import json
import os
import random
import re
import sys
import unicodedata
from . import db, scheduler, llm, notes, interview
from datetime import date

DEFAULT_DB = None  # db.init_db will use default

def add_cmd(args):
    db.init_db(args.db)
    tags = args.tags.split(',') if args.tags else []
    subject = getattr(args, 'subject', None)
    direction = getattr(args, 'direction', None)

    # AI 出题模式：用户只给主题，大模型出题 + 批改（两层）
    if args.topic:
        if not llm.is_configured():
            print('错误：--topic 需要配置 LLM。请设置 MNEMOSYNE_LLM_API_KEY 或写入 config.json。')
            return 1
        if not direction:
            direction = _choose_direction(db, subject, args.db)
        try:
            question, answer = llm.generate_card(args.topic, direction)
        except Exception as e:
            print('[AI 出题失败] ' + str(e))
            return 1

        print('\n[第一层] AI 出题：')
        print(question)
        user_answer = input('你的回答：').strip()

        # 第二层：批改
        if user_answer:
            try:
                score, feedback = llm.evaluate_answer(question, answer, user_answer)
            except Exception as e:
                print('[AI 批改失败] ' + str(e))
                score, feedback = None, None
            if score is not None:
                verdict = '正确' if score >= 3 else '错误'
                print('\n[第二层] AI 批改：{0}（{1}/5）'.format(verdict, score))
                if feedback:
                    print('反馈：' + feedback)
        else:
            print('未作答，跳过批改。')

        print('\n参考答案：')
        print(answer)
        tags.append('topic:' + args.topic)
        db.add_card(question, answer, [], [], tags, subject, direction, args.db)
        print('\n已添加卡片（问题 + 参考答案）。')
        if direction:
            print('已归入方向：{0}'.format(direction))
        return 0

    # 手动模式：直接给问答
    if not args.q or not args.a:
        print('错误：请提供 --q 和 --a 手动添加，或用 --topic 让 AI 出题。')
        return 1
    examples = args.example or []
    files = args.file or []
    db.add_card(args.q, args.a, examples, files, tags, subject, direction, args.db)
    print('Added card.')
    return 0

KNOWN_SUBJECTS = ('英语', '嵌入式', '数学')
EXCLUDED_DIRECTIONS = ('笔试题',)


def _infer_subject(path):
    """从笔记文件路径推断学科分区名（如 Makedown/嵌入式/编程语言/C/x.md → 嵌入式）。"""
    if not path:
        return None
    parts = [p for p in os.path.abspath(path).split(os.sep) if p]
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] in KNOWN_SUBJECTS:
            return parts[i]
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))
    if parent and parent not in ('.', '', os.sep):
        return parent
    return None


def _infer_direction(path, subject=None):
    """从笔记文件路径推断方向名（学科分区下的直接子目录，如 编程语言 / MCU）。"""
    if not path or not subject:
        return None
    parts = [p for p in os.path.abspath(path).split(os.sep) if p]
    idx = -1
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] == subject:
            idx = i
            break
    if idx == -1:
        return None
    for j in range(idx + 1, len(parts)):
        name = parts[j]
        if j < len(parts) - 1:
            if name in EXCLUDED_DIRECTIONS:
                return None
            return name
        break
    return None


def _choose_direction(db, subject, db_path):
    """交互式选择方向。返回方向名或 None（全部/不限定）。"""
    directions = db.list_directions(subject, db_path)
    if not directions:
        return None
    print('\n请选择方向：')
    print('  0. 全部')
    for i, d in enumerate(directions, start=1):
        print('  {0}. {1}'.format(i, d))
    sel = input('输入编号（回车=全部）：').strip() or '0'
    try:
        idx = int(sel)
        if 1 <= idx <= len(directions):
            return directions[idx - 1]
    except ValueError:
        pass
    return None


def import_cmd(args):
    db.init_db(args.db)
    tags = args.tags.split(',') if args.tags else []
    subject = getattr(args, 'subject', None) or _infer_subject(args.file)
    direction = getattr(args, 'direction', None) or _infer_direction(args.file, subject)
    count = notes.import_markdown_file(args.file, tags, subject, direction, args.db)
    print('Imported {0} card(s) from {1}'.format(count, args.file))
    if subject:
        print('已归入分区：{0}'.format(subject))
    if direction:
        print('已归入方向：{0}'.format(direction))
    return 0


def sync_cmd(args):
    db.init_db(args.db)
    tags = args.tags.split(',') if args.tags else []
    subject = getattr(args, 'subject', None) or _infer_subject(args.file)
    direction = getattr(args, 'direction', None) or _infer_direction(args.file, subject)
    updated, added = notes.sync_markdown_file(args.file, tags, subject, direction, args.db)
    print('Synced {0}: {1} updated, {2} added'.format(args.file, updated, added))
    if subject:
        print('已归入分区：{0}'.format(subject))
    if direction:
        print('已归入方向：{0}'.format(direction))
    return 0


def list_cmd(args):
    db.init_db(args.db)
    cards = db.list_cards(args.db, getattr(args, 'subject', None), getattr(args, 'direction', None))
    for c in cards:
        print(f"{c['id']}: {c['question']}  next: {c['next_review']}  ease:{c['ease']}")

class QuitReview(Exception):
    """用户输入 #q / #Q 时抛出，提前结束本次复习。"""


def _is_quit(s):
    """判断输入是否为退出指令（#q / #Q）。"""
    return (s or '').strip() in ('#q', '#Q')


def _ask_quality():
    while True:
        raw = input('Quality (0-5): ').strip()
        if _is_quit(raw):
            raise QuitReview()
        try:
            q = int(raw)
            if 0 <= q <= 5:
                return q
        except Exception:
            pass
        print('请输入 0-5 的整数')


def _explanation_points(text):
    """把解析文本拆成分点列表：优先按换行分点；单行段落按 A./1. 编号拆分。"""
    text = str(text or '').strip()
    if not text:
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) > 1:
        return lines
    # 单行：按 "A." "B." 或 "1." "2." 编号拆分（避免误拆 "ADC." 之类的词）
    idxs = [m.start() for m in re.finditer(r'(?<![A-Za-z0-9])(?:[A-D]|\d{1,2})[\.、．:：]', text)]
    if len(idxs) >= 2:
        parts = []
        for i, s in enumerate(idxs):
            e = idxs[i + 1] if i + 1 < len(idxs) else len(text)
            part = text[s:e].strip()
            if part:
                parts.append(part)
        if len(parts) >= 2:
            return parts
    return [text]


def _print_explanation(text):
    """分点打印解析，避免一大段挤在一起。"""
    points = _explanation_points(text)
    if not points:
        return
    print('解析：')
    for p in points:
        print('  · ' + p)


def _print_answer_details(examples, files):
    if examples:
        try:
            exs = json.loads(examples)
            if exs:
                print('\nExamples:')
                for e in exs:
                    print(' -', e)
        except Exception:
            pass
    if files:
        try:
            fls = json.loads(files)
            if fls:
                print('\nFiles:')
                for f in fls:
                    print(' -', f)
        except Exception:
            pass


def review_cmd(args):
    db.init_db(args.db)
    subject = getattr(args, 'subject', None)
    direction = getattr(args, 'direction', None)
    if not direction:
        direction = _choose_direction(db, subject, args.db)
    rows = db.get_due_cards(date.today(), args.db, subject, direction)
    if not rows:
        if subject or direction:
            scope = ' / '.join([p for p in (subject, direction) if p])
            print('范围「{0}」今日无到期卡片。'.format(scope))
        else:
            print('No cards due today.')
        return
    total = len(rows)
    use_llm = (not args.no_llm) and llm.is_configured()
    ai_failures = 0
    profile = db.get_profile(args.db)
    weaknesses = db.get_weaknesses(args.db)
    weakness_tags = [w['tag'] for w in weaknesses]
    strengths = db.get_strengths(args.db)
    strength_tags = [w['tag'] for w in strengths]
    strength_levels = {str(w.get('tag') or '').strip(): int(w.get('level') or 0) for w in strengths}
    if weakness_tags:
        print('\n[画像] 当前薄弱点（等级最低）：{0}'.format('、'.join('{0}（{1}级）'.format(w['tag'], w.get('level') or 0) for w in weaknesses)))
    if strength_tags:
        print('[画像] 当前擅长点：{0}'.format('、'.join('{0}（{1}级）'.format(w['tag'], w.get('level') or 0) for w in strengths)))

    # 满级擅长点（牢固掌握）：关联卡片几张融合出题，融入日常复习
    maxed_tags = [s['tag'] for s in strengths if int(s.get('level') or 0) >= db.STRENGTH_MAX_LEVEL]

    # 构建复习任务列表：满级擅长点的卡片分组融合，其余单卡复习
    fusion_pool = {}   # tag -> [row, ...]
    single_rows = []
    if use_llm and maxed_tags:
        for r in rows:
            card = _row_to_card_dict(r)
            matched = None
            for t in maxed_tags:
                if _card_matches_strength(card, t):
                    matched = t
                    break
            if matched:
                fusion_pool.setdefault(matched, []).append(r)
            else:
                single_rows.append(r)
    else:
        single_rows = list(rows)

    tasks = []  # (kind, tag, [rows])，kind ∈ {'fusion', 'single'}
    for tag, pool in fusion_pool.items():
        i = 0
        while i < len(pool):
            batch = pool[i:i + 3]
            if len(batch) >= 2:
                tasks.append(('fusion', tag, batch))
            else:
                single_rows.extend(batch)
            i += len(batch)
    for r in single_rows:
        tasks.append(('single', None, [r]))

    total = len(tasks)
    fusion_count = sum(1 for t in tasks if t[0] == 'fusion')
    print('\n=== 开始复习：共 {0} 题 ==='.format(total))
    if fusion_count:
        print('[融合题] 满级擅长点卡片将合并为 {0} 道融合题（答对整组卡片都记对，答错整组都记错）'.format(fusion_count))

    # 本次复习统计
    correct_count = 0
    wrong_count = 0
    wrong_items = []  # 答错题目 {'question','answer'}
    correct_items = []  # 答对题目 {'question','answer'}
    redo_items = []  # 错题重做队列（答错后换一种问法重做，答对为止）

    def run_choice(question, answer, related_strengths=None, related_weaknesses=None):
        """选择题轮次：AI 出单选题并判对错。返回 (quality, weakness_tag, strength_tag, asked_q)，失败返回 (None, None, None, None)。

        related_strengths：仅与该卡片相关的擅长点（用于深化）；None 时回退到全部擅长点。
        related_weaknesses：仅与该卡片相关的薄弱点（用于强化）；None 时回退到全部薄弱点。
        """
        if related_strengths is None:
            related_strengths = strengths
        if related_weaknesses is None:
            related_weaknesses = weakness_tags
        try:
            hist = db.get_weakness_history(db_path=args.db)
            shist = db.get_strength_history(db_path=args.db)
            choice = llm.generate_choice_question(question, answer, related_weaknesses, hist, related_strengths, shist)
        except Exception as e:
            print('[AI 出选择题失败] ' + str(e))
            return None, None, None, None
        if not choice:
            return None, None, None, None
        print('\n[AI 选择题] ' + choice['question'])
        for i, opt in enumerate(choice['options']):
            print('  {0}. {1}'.format(chr(ord('A') + i), opt))
        raw_choice = input('你的选择（A/B/C/D）：').strip()
        if _is_quit(raw_choice):
            raise QuitReview()
        user_choice = raw_choice.upper()
        if not user_choice:
            print('未作答，按未掌握处理。')
            return 0, choice.get('weakness_tag'), choice.get('strength_tag'), choice['question']
        if user_choice == choice['correct']:
            print('回答正确！')
            return 5, choice.get('weakness_tag'), choice.get('strength_tag'), choice['question']
        ci = ord(choice['correct']) - ord('A')
        correct_text = choice['options'][ci] if 0 <= ci < len(choice['options']) else choice['correct']
        print('回答错误，正确答案是 {0}. {1}'.format(choice['correct'], correct_text))
        # 答错给出每个选项的解析：优先用自带 answer，缺失时兜底生成
        explanation = str(choice.get('answer') or '').strip()
        if not explanation:
            try:
                explanation = llm.generate_explanation(choice['question'], choice['correct'], choice['options'], answer) or ''
            except Exception:
                explanation = ''
        if explanation:
            _print_explanation(explanation)
        return 0, choice.get('weakness_tag'), choice.get('strength_tag'), choice['question']

    def run_fill(question, answer, related_strengths=None, related_weaknesses=None):
        """填空题轮次：AI 出填空题并判分。返回 (quality, weakness_tag, strength_tag, asked_q)，失败返回 (None, None, None, None)。

        related_strengths：仅与该卡片相关的擅长点（用于深化）；None 时回退到全部擅长点。
        related_weaknesses：仅与该卡片相关的薄弱点（用于强化）；None 时回退到全部薄弱点。
        """
        if related_strengths is None:
            related_strengths = strengths
        if related_weaknesses is None:
            related_weaknesses = weakness_tags
        try:
            hist = db.get_weakness_history(db_path=args.db)
            shist = db.get_strength_history(db_path=args.db)
            fb = llm.generate_fill_blank_question(question, answer, related_weaknesses, hist, related_strengths, shist)
        except Exception as e:
            print('[AI 出填空题失败] ' + str(e))
            return None, None, None, None
        if not fb:
            return None, None, None, None
        print('\n[AI 填空题] ' + fb['question'])
        user_answer = input('你的答案：').strip()
        if _is_quit(user_answer):
            raise QuitReview()
        if not user_answer:
            print('未作答，按未掌握处理。')
            return 0, fb.get('weakness_tag'), fb.get('strength_tag'), fb['question']
        try:
            score, feedback = llm.evaluate_answer(question, fb['answer'], user_answer)
        except Exception as e:
            print('[AI 判分失败] ' + str(e))
            score, feedback = None, None
        if score is not None:
            print('AI 评分：{0}/5'.format(score))
            if feedback:
                print('反馈：' + feedback)
            return score, fb.get('weakness_tag'), fb.get('strength_tag'), fb['question']
        print('请自评：')
        return _ask_quality(), fb.get('weakness_tag'), fb.get('strength_tag'), fb['question']

    def run_fusion(tag, level, card_dicts):
        """融合题：把多张满级卡片融合成一道单选题。返回 True/False（对错），AI 失败返回 None。"""
        past = db.get_fusion_history(db_path=args.db)
        try:
            fq = llm.generate_fusion_question(tag, level, card_dicts, 'choice', past)
        except Exception as e:
            print('[AI 出融合题失败] ' + str(e))
            return None
        if not fq:
            return None
        print('\n[融合题 · 单选] ' + fq['question'])
        if fq.get('knowledge_points'):
            print('涉及知识点：' + ' + '.join(fq['knowledge_points']))
        for j, opt in enumerate(fq.get('options') or []):
            print('  {0}. {1}'.format(chr(ord('A') + j), opt))
        raw = input('你的选择（A/B/C/D）：').strip()
        if _is_quit(raw):
            raise QuitReview()
        user = raw.upper()
        if not user:
            print('未作答，按答错处理。')
            return False
        correct_letter = str(fq.get('correct') or '').strip().upper()
        correct = bool(user) and user == correct_letter
        opts = fq.get('options') or []
        ci = ord(correct_letter) - ord('A')
        correct_text = opts[ci] if 0 <= ci < len(opts) else correct_letter
        if correct:
            print('回答正确！正确答案是 {0}. {1}'.format(correct_letter, correct_text))
        else:
            print('回答错误，正确答案是 {0}. {1}'.format(correct_letter, correct_text))
        # 不论对错都给解析：优先用融合题自带的 answer，缺失时补一次 LLM 生成
        explanation = str(fq.get('answer') or '').strip()
        if not explanation:
            try:
                explanation = llm.generate_explanation(fq['question'], correct_letter, opts, None) or ''
            except Exception as e:
                print('[生成解析失败] ' + str(e))
                explanation = ''
        if explanation:
            _print_explanation(explanation)
        raw = input('\n按回车查看知识点回顾（输入 #q 退出复习）...').strip()
        if _is_quit(raw):
            raise QuitReview()
        db.record_fusion_question(tag, fq['question'], fq.get('answer') or fq.get('correct') or '', 'choice', correct, args.db)
        return correct

    # 用户自选题型
    qtype = args.type
    if use_llm and not qtype:
        print('\n请选择题型：')
        print('  1. 选择（单选题）')
        print('  2. 填空')
        while True:
            sel = input('输入 1/2（回车默认选择）：').strip() or '1'
            if _is_quit(sel):
                print('已退出今日复习。')
                return
            if sel in ('1', '2'):
                qtype = {'1': 'choice', '2': 'fill'}[sel]
                break
            print('请输入 1 或 2')

    def finish_single_card(r, quality, weakness_tag=None, strength_tag=None):
        """记录单张卡片的结果：统计对错、薄弱/擅长点升降、调度更新、复习记录。"""
        nonlocal correct_count, wrong_count, weakness_tags, strengths, strength_tags
        card_id, question, answer, examples, files, tags, subject, direction, created_at, updated_at, ease, interval, repetition, next_review = r
        if quality >= 3:
            correct_count += 1
            correct_items.append({'question': question, 'answer': answer})
            if weakness_tag:
                db.bump_strength_level(weakness_tag, True, args.db)
                print('[薄弱点] 「{0}」答对，等级 +1（提升后自动脱离薄弱点）。'.format(weakness_tag))
            if strength_tag:
                db.bump_strength_level(strength_tag, True, args.db)
        else:
            wrong_count += 1
            wrong_items.append({'question': question, 'answer': answer})
            if weakness_tag:
                # 薄弱点已是等级最低，答错保持等级不变（持续强化，不进一步降级）
                pass
            if strength_tag:
                removed_s = db.bump_strength_level(strength_tag, False, args.db)
                if removed_s:
                    strengths = [s for s in strengths if s.get('tag') != strength_tag]
                    strength_tags = [t for t in strength_tags if t != strength_tag]
                    print('[擅长点] 「{0}」等级降为 0，已从画像移除。'.format(strength_tag))
                elif strength_levels.get(strength_tag, 0) >= db.STRENGTH_MAX_LEVEL:
                    print('[擅长点] 「{0}」已达 {1} 级（牢固掌握），工程/思考题答错不降级。'.format(strength_tag, strength_levels.get(strength_tag)))
        if weakness_tag:
            db.record_weakness_question(weakness_tag, question, answer, qtype, quality >= 3, args.db)
        if strength_tag:
            db.record_strength_question(strength_tag, question, answer, qtype, quality >= 3, args.db)
        new_ease, new_interval, new_repetition, next_rev = scheduler.sm2_update(ease or 2.5, interval or 0, repetition or 0, quality, profile)
        db.update_card_schedule(card_id, new_ease, new_interval, new_repetition, next_rev, args.db)
        db.record_review(card_id, quality, db_path=args.db)
        print('已更新：下次复习 {0}'.format(next_rev))

    # ---- 错题重做阶段 ----
    def _redo_choice(question, answer, avoid, related_strengths=None, related_weaknesses=None):
        """错题重做：换一种问法出单选题并判分。返回 (result, asked_q)，result ∈ {True, False, None}。"""
        if related_strengths is None:
            related_strengths = strengths
        if related_weaknesses is None:
            related_weaknesses = weakness_tags
        try:
            hist = db.get_weakness_history(db_path=args.db)
            shist = db.get_strength_history(db_path=args.db)
            choice = llm.generate_choice_question(question, answer, related_weaknesses, hist, related_strengths, shist, avoid_questions=avoid)
        except Exception as e:
            print('[AI 出选择题失败] ' + str(e))
            return None, None
        if not choice:
            return None, None
        print('\n[错题重做 · 单选题] ' + choice['question'])
        for i, opt in enumerate(choice['options']):
            print('  {0}. {1}'.format(chr(ord('A') + i), opt))
        raw = input('你的选择（A/B/C/D）：').strip()
        if _is_quit(raw):
            raise QuitReview()
        user = raw.upper()
        if not user:
            print('未作答，按答错处理。')
            return False, choice['question']
        if user == choice['correct']:
            print('回答正确！')
            return True, choice['question']
        ci = ord(choice['correct']) - ord('A')
        correct_text = choice['options'][ci] if 0 <= ci < len(choice['options']) else choice['correct']
        print('回答错误，正确答案是 {0}. {1}'.format(choice['correct'], correct_text))
        explanation = str(choice.get('answer') or '').strip()
        if not explanation:
            try:
                explanation = llm.generate_explanation(choice['question'], choice['correct'], choice['options'], answer) or ''
            except Exception:
                explanation = ''
        if explanation:
            _print_explanation(explanation)
        return False, choice['question']

    def _redo_fill(question, answer, avoid, related_strengths=None, related_weaknesses=None):
        """错题重做：换一种问法出填空题并判分。返回 (result, asked_q)，result ∈ {True, False, None}。"""
        if related_strengths is None:
            related_strengths = strengths
        if related_weaknesses is None:
            related_weaknesses = weakness_tags
        try:
            hist = db.get_weakness_history(db_path=args.db)
            shist = db.get_strength_history(db_path=args.db)
            fb = llm.generate_fill_blank_question(question, answer, related_weaknesses, hist, related_strengths, shist, avoid_questions=avoid)
        except Exception as e:
            print('[AI 出填空题失败] ' + str(e))
            return None, None
        if not fb:
            return None, None
        print('\n[错题重做 · 填空题] ' + fb['question'])
        user_answer = input('你的答案：').strip()
        if _is_quit(user_answer):
            raise QuitReview()
        if not user_answer:
            print('未作答，按答错处理。')
            return False, fb['question']
        try:
            score, feedback = llm.evaluate_answer(question, fb['answer'], user_answer)
        except Exception as e:
            print('[AI 判分失败] ' + str(e))
            score, feedback = None, None
        if score is not None:
            print('AI 评分：{0}/5'.format(score))
            if feedback:
                print('反馈：' + feedback)
            return score >= 3, fb['question']
        print('请自评：')
        return _ask_quality() >= 3, fb['question']

    def _redo_local(question, answer):
        """错题重做本地模式：显示原卡片、回车看答案后自评。返回 True/False。"""
        print('\nQuestion:')
        print(question)
        raw = input('按回车查看答案（输入 #q 退出复习）...').strip()
        if _is_quit(raw):
            raise QuitReview()
        print('\n【知识点回顾】')
        print('Q: {0}'.format(question or ''))
        print('\nA:')
        print(answer)
        return _ask_quality() >= 3

    def _redo_single(item):
        """重做一道单卡错题。返回 True(答对)/False(仍错)。"""
        question = item['question']
        answer = item['answer']
        avoid = item.get('avoid') or []
        related_strengths = item.get('related_strengths')
        related_weaknesses = item.get('related_weaknesses')
        result = None
        asked = None
        if use_llm:
            if item.get('qtype') == 'fill':
                result, asked = _redo_fill(question, answer, avoid, related_strengths, related_weaknesses)
            else:
                result, asked = _redo_choice(question, answer, avoid, related_strengths, related_weaknesses)
            if asked:
                item.setdefault('avoid', []).append(asked)
        if result is None:
            # 未启用 LLM 或 AI 出题失败：降级本地
            result = _redo_local(question, answer)
        return result

    def _redo_fusion(item):
        """重做一道融合错题。返回 True(答对)/False(仍错)。"""
        tag = item['tag']
        level = item['level']
        card_dicts = item['card_dicts']
        past = db.get_fusion_history(db_path=args.db)
        try:
            fq = llm.generate_fusion_question(tag, level, card_dicts, 'choice', past)
        except Exception as e:
            print('[AI 出融合题失败] ' + str(e))
            fq = None
        if fq:
            print('\n[错题重做 · 融合题] ' + fq['question'])
            if fq.get('knowledge_points'):
                print('涉及知识点：' + ' + '.join(fq['knowledge_points']))
            for j, opt in enumerate(fq.get('options') or []):
                print('  {0}. {1}'.format(chr(ord('A') + j), opt))
            raw = input('你的选择（A/B/C/D）：').strip()
            if _is_quit(raw):
                raise QuitReview()
            user = raw.upper()
            correct_letter = str(fq.get('correct') or '').strip().upper()
            correct = bool(user) and user == correct_letter
            opts = fq.get('options') or []
            ci = ord(correct_letter) - ord('A')
            correct_text = opts[ci] if 0 <= ci < len(opts) else correct_letter
            if correct:
                print('回答正确！正确答案是 {0}. {1}'.format(correct_letter, correct_text))
            else:
                print('回答错误，正确答案是 {0}. {1}'.format(correct_letter, correct_text))
            explanation = str(fq.get('answer') or '').strip()
            if not explanation:
                try:
                    explanation = llm.generate_explanation(fq['question'], correct_letter, opts, None) or ''
                except Exception:
                    explanation = ''
            if explanation:
                _print_explanation(explanation)
            # 记录历史便于后续换角度去重（不影响等级/调度）
            db.record_fusion_question(tag, fq['question'], fq.get('answer') or fq.get('correct') or '', 'choice', correct, args.db)
            return correct
        # AI 出题失败：降级逐张本地
        print('[提示] 融合题重做出题失败，该组卡片改为逐张本地复习。')
        all_ok = True
        for c in card_dicts:
            if not _redo_local(c.get('question') or '', c.get('answer') or ''):
                all_ok = False
        return all_ok

    def run_redo_phase():
        """错题重做阶段：答错题换一种问法重做，答对为止；不扣/不加等级，不更新调度。"""
        if not redo_items:
            return
        print('\n' + '=' * 50)
        print('【错题重做】本次答错 {0} 题，现在换一种问法重新作答，答对为止。'.format(len(redo_items)))
        print('说明：此阶段答对不加等级、答错不扣等级、不更新复习计划，仅用于当天巩固记忆。')
        still_wrong = list(redo_items)
        round_no = 1
        while still_wrong:
            print('\n--- 错题重做 第 {0} 轮：共 {1} 题 ---'.format(round_no, len(still_wrong)))
            next_round = []
            for idx, item in enumerate(still_wrong, start=1):
                print('\n' + '-' * 40)
                print('[重做 {0}/{1}]'.format(idx, len(still_wrong)))
                if item['kind'] == 'fusion':
                    ok = _redo_fusion(item)
                else:
                    ok = _redo_single(item)
                if not ok:
                    next_round.append(item)
            still_wrong = next_round
            round_no += 1
            if still_wrong:
                print('\n仍有 {0} 题未答对，进入下一轮...'.format(len(still_wrong)))
        print('\n错题重做完成：所有错题均已答对。')

    try:
        for index, task in enumerate(tasks, start=1):
            kind, tag, task_rows = task
            print('\n' + '=' * 50)
            remaining = total - index
            print('[复习进度] {0}/{1}，已完成 {2}，剩余 {3}'.format(index, total, index - 1, remaining))

            # ---- 融合题分支：满级擅长点卡片合并出题 ----
            if kind == 'fusion':
                level = strength_levels.get(tag, db.STRENGTH_MAX_LEVEL)
                card_dicts = [_row_to_card_dict(r) for r in task_rows]
                print('[融合题] 擅长点「{0}」（{1}级·牢固掌握）：合并 {2} 张卡片出题'.format(tag, level, len(task_rows)))
                correct = run_fusion(tag, level, card_dicts)

                if correct is None:
                    # AI 出融合题失败，退回逐张本地复习
                    print('[提示] 融合题出题失败，该组卡片改为逐张本地复习。')
                    for fr in task_rows:
                        fcid, fq, fa, fex, ffiles, ftags, fsubject, fdirection, fc, fu, fease, finterval, frep, fnext = fr
                        print('\nQuestion:')
                        print(fq)
                        raw = input('按回车查看答案（输入 #q 退出复习）...').strip()
                        if _is_quit(raw):
                            raise QuitReview()
                        print('\n【知识点回顾】')
                        print('Q: {0}'.format(fq or ''))
                        print('\nA:')
                        print(fa)
                        _print_answer_details(fex, ffiles)
                        fq_quality = _ask_quality()
                        finish_single_card(fr, fq_quality)
                        if fq_quality < 3:
                            fcd = _row_to_card_dict(fr)
                            redo_items.append({'kind': 'single', 'question': fq, 'answer': fa, 'qtype': qtype, 'avoid': [], 'related_strengths': _strengths_for_card(fcd, strengths), 'related_weaknesses': _weaknesses_for_card(fcd, weaknesses)})
                    continue

                # 作答完成后，先列举本组融合的卡片，再逐张展示完整内容供回顾
                print('\n【融合的卡片】（共 {0} 张）'.format(len(task_rows)))
                for i, fr in enumerate(task_rows, start=1):
                    fcid, fq, fa, fex, ffiles, ftags, fsubject, fdirection, fc, fu, fease, finterval, frep, fnext = fr
                    print('  {0}. {1}'.format(i, fq or ''))
                for fr in task_rows:
                    fcid, fq, fa, fex, ffiles, ftags, fsubject, fdirection, fc, fu, fease, finterval, frep, fnext = fr
                    print('\n【知识点回顾】')
                    print('Q: {0}'.format(fq or ''))
                    print('\nA:')
                    print(fa)
                    _print_answer_details(fex, ffiles)

                # 答对整组记对、答错整组记错
                quality = 5 if correct else 0
                for fr in task_rows:
                    finish_single_card(fr, quality)
                print('融合题整组 {0} 张卡片已全部记为「{1}」'.format(len(task_rows), '答对' if correct else '答错'))
                if not correct:
                    redo_items.append({'kind': 'fusion', 'tag': tag, 'level': level, 'card_dicts': card_dicts})
                continue

            # ---- 单卡分支 ----
            card_id, question, answer, examples, files, tags, subject, direction, created_at, updated_at, ease, interval, repetition, next_review = task_rows[0]
            quality = None
            weakness_tag = None
            strength_tag = None
            asked_q = None
            # 仅保留与当前卡片真正相关的擅长点/薄弱点，避免把无关知识点（如 ADC）深化/强化到本卡片
            card_dict = _row_to_card_dict(task_rows[0])
            related_strengths = _strengths_for_card(card_dict, strengths)
            related_weaknesses = _weaknesses_for_card(card_dict, weaknesses)

            if use_llm:
                if qtype == 'choice':
                    quality, weakness_tag, strength_tag, asked_q = run_choice(question, answer, related_strengths, related_weaknesses)
                elif qtype == 'fill':
                    quality, weakness_tag, strength_tag, asked_q = run_fill(question, answer, related_strengths, related_weaknesses)

                if quality is not None:
                    ai_failures = 0
                else:
                    ai_failures += 1
                    if ai_failures >= 3:
                        use_llm = False
                        print('\n[提示] AI 服务连续失败，剩余题目改用本地模式（回车看答案 → 自评 0-5）。')
                    else:
                        print('[提示] 本题 AI 出题失败，改用本地模式作答。')

            if quality is None:
                # 本地模式：先显示问题，作答思考后回车查看答案
                print('\nQuestion:')
                print(question)
                raw = input('按回车查看答案（输入 #q 退出复习）...').strip()
                if _is_quit(raw):
                    raise QuitReview()

            # 作答完成后，展示该卡片完整内容（题目 + 答案 + 示例 + 文件）供回顾
            print('\n【知识点回顾】')
            print('Q: {0}'.format(question or ''))
            print('\nA:')
            print(answer)
            _print_answer_details(examples, files)

            if quality is None:
                # 本地模式：看完答案后自评
                quality = _ask_quality()

            finish_single_card(task_rows[0], quality, weakness_tag, strength_tag)
            if quality < 3:
                redo_items.append({'kind': 'single', 'question': question, 'answer': answer, 'qtype': qtype, 'avoid': [asked_q] if asked_q else [], 'related_strengths': related_strengths, 'related_weaknesses': related_weaknesses})

        # 主复习循环结束：进入错题重做阶段（答错题换一种问法重做，答对为止）
        run_redo_phase()
    except QuitReview:
        print('\n已退出今日复习，已完成的题目进度已保存。')
    finally:
        # 复习结束总结：答对/答错统计 + 提炼薄弱点标签写入画像
        print('\n' + '=' * 50)
        if correct_count + wrong_count == 0:
            print('本次未作答，已退出复习。')
        else:
            print('本次复习总结')
            print('答对：{0} 题，答错：{1} 题'.format(correct_count, wrong_count))
            # 薄弱点不再从答错题提炼，而是由擅长点等级动态决定（等级最低的一批）

            # 从答对的题提炼擅长点写入画像
            if correct_items:
                stags = []
                if llm.is_configured():
                    try:
                        stags = llm.extract_strength_tags(correct_items)
                    except Exception as e:
                        print('[提炼擅长点失败] ' + str(e))
                if stags:
                    db.add_strength_tags(stags, args.db)
                    print('已更新擅长点标签：{0}'.format('、'.join(stags)))
                    print('下次复习 AI 会围绕这些擅长点适当深化出题，答对相关题等级 +1，答错 -1。')
                else:
                    print('（未能提炼擅长点标签。）')
            else:
                print('全部答错，无新增擅长点。')


def interview_cmd(args):
    db.init_db(args.db)
    if not llm.is_configured():
        print('错误：面试功能需要配置 LLM。请设置 MNEMOSYNE_LLM_API_KEY 或写入 config.json。')
        return 1
    topic = args.topic or 'mix'
    num = args.num or 6

    profile = db.get_profile(args.db)
    projects = str(profile.get('projects') or '').strip() if profile else ''
    skills = str(profile.get('skills') or '').strip() if profile else ''
    if not projects and not skills:
        print('错误：画像中暂无项目经验或专业技能。请先设置画像：')
        print('  mnemosyne profile set --name 姓名 --projects "项目经验" --skills "专业技能"')
        return 1

    scope = {'c': 'C 语言', 'stm32': '嵌入式软件', 'mix': '项目经验与专业技能'}.get(topic, topic)
    print('\n=== AI 模拟面试（{0} 题，由易到难）==='.format(num))
    print('面试范围：' + scope)
    print('出题依据：画像中的项目经验 + 专业技能')
    print('每道题请直接作答，答完由面试官点评并进入下一题。\n')

    # 跨次去重：读取历史面试问过的题，避免热门题反复出现
    past_questions = db.get_recent_interview_questions(db_path=args.db)
    # 跨次出题策略：已答对的题不再问，答错的题下次换个问法再考
    mastered = db.get_mastered_interview_questions(db_path=args.db)
    failed = db.get_failed_interview_questions(db_path=args.db)

    history = []
    asked_this_round = []
    for i in range(1, num + 1):
        history_text = interview.format_history(history)
        # 本次已问过的题也要纳入去重
        avoid = list(past_questions) + asked_this_round
        try:
            q = llm.generate_interview_question(projects, history_text, topic, i, num, avoid, skills, mastered=mastered, failed=failed)
        except Exception as e:
            print('[面试官出题失败] ' + str(e))
            break
        if not q:
            print('[面试官出题失败] 请稍后重试。')
            break
        asked_this_round.append(q['question'])

        diff_label = {'easy': '基础', 'medium': '进阶', 'hard': '深入'}.get(q.get('difficulty'), '')
        print('\n[第 {0}/{1} 题]{2}'.format(i, num, ('（' + diff_label + '）') if diff_label else ''))
        print(q['question'])
        user_answer = input('你的回答：').strip()
        if not user_answer:
            user_answer = '（未作答）'

        score, feedback, gaps, explanation = None, None, [], ''
        try:
            score, feedback, gaps, explanation = llm.evaluate_interview_answer(q['question'], q.get('reference', ''), user_answer)
        except Exception as e:
            print('[点评失败] ' + str(e))
        if score is None:
            score = 0
        print('面试官点评（{0}/5）：{1}'.format(score, feedback or ''))
        # 分析用户答案哪里不足
        if gaps:
            print('\n【不足分析】你的回答还缺这些：')
            for g in gaps:
                print('  - ' + g)
        # 本题详细解析，帮助当场彻底理解
        if explanation:
            print('\n【解析】')
            print(explanation)
        # 即时展示本题参考答案（技术正确要点），帮助当场查漏补缺
        reference = q.get('reference', '')
        if reference:
            print('\n参考答案：')
            print(reference)

        # 记录本题答题结果：答对的题下次不再问，答错的题下次换个问法再考
        try:
            db.record_interview_result(
                question=q['question'],
                topic=topic,
                score=score,
                user_answer=user_answer,
                reference=q.get('reference', ''),
                difficulty=q.get('difficulty', ''),
                correct=(score >= 3),
                knowledge_point=q.get('knowledge_point') or '',
                db_path=args.db,
            )
        except Exception as e:
            print('[记录面试结果失败] ' + str(e))

        history.append({
            'question': q['question'],
            'reference': q.get('reference', ''),
            'user_answer': user_answer,
            'score': score,
            'feedback': feedback or '',
            'difficulty': q.get('difficulty', ''),
            'knowledge_point': q.get('knowledge_point', ''),
            'gaps': gaps,
            'explanation': explanation,
        })

    if not history:
        print('本次面试未产生任何问答。')
        return 1

    # 每道题的答题结果已在答题过程中通过 record_interview_result 记录，这里不再重复记录，避免去重数据翻倍。

    print('\n正在生成面试评价报告...')
    try:
        report = llm.generate_interview_report(interview.format_history(history))
    except Exception as e:
        print('[生成报告失败] ' + str(e))
        report = None

    if report:
        print('\n' + '=' * 50)
        print('面试评价报告')
        print('=' * 50)
        print('总分：{0}/100'.format(report.get('total_score', '-')))
        print('总评：' + str(report.get('summary', '')))
        strengths = report.get('strengths') or []
        if strengths:
            print('\n【强项】')
            for s in strengths:
                print('  + ' + str(s))
            # 把面试强项提炼为擅长点标签写入画像
            try:
                stags = llm.extract_strength_tags_from_text([str(s) for s in strengths])
            except Exception as e:
                print('[提炼擅长点失败] ' + str(e))
                stags = []
            if stags:
                db.add_strength_tags(stags, args.db)
                print('已将面试强项写入画像擅长点：{0}'.format('、'.join(stags)))
        weaknesses = report.get('weaknesses') or []
        if weaknesses:
            print('\n【薄弱点】')
            for w in weaknesses:
                if isinstance(w, dict):
                    print('  - ' + str(w.get('topic', '')))
                else:
                    print('  - ' + str(w))
        print('\n【建议】' + str(report.get('suggestion', '')))

        # 把薄弱点匹配到复习卡库中已有的卡片，标记为今日到期，强化训练
        weaknesses = report.get('weaknesses') or []
        weaknesses = [w for w in weaknesses if isinstance(w, dict) and str(w.get('question') or '').strip()]
        if weaknesses:
            existing = db.list_cards(args.db)
            if existing:
                print('\n正在将薄弱点匹配到已有复习卡...')
                matched = llm.match_weaknesses_to_cards(weaknesses, existing)
                matched_ids = list(dict.fromkeys([cid for cid in matched if cid is not None]))
                if matched_ids:
                    n = db.mark_cards_due(matched_ids, args.db)
                    print('已将 {0} 张相关复习卡标记为今日到期，`mnemosyne review` 会调出这些卡片做强化训练。'.format(n))
                unmatched = sum(1 for cid in matched if cid is None)
                if unmatched:
                    print('另有 {0} 个薄弱点在复习卡库中未找到对应卡片，已跳过。'.format(unmatched))
            else:
                print('\n复习卡库为空，无法匹配薄弱点进行强化。')
    else:
        print('\n（未能生成报告，但面试过程已结束。）')

    # 面试结束总结：逐题回顾（含题目、你的回答、参考答案、得分）
    print('\n' + '=' * 50)
    print('逐题回顾总结（含参考答案）')
    print('=' * 50)
    for idx, h in enumerate(history, start=1):
        diff_label = _INTERVIEW_DIFF_LABEL.get(h.get('difficulty') or '', '')
        verdict = '答对' if (h.get('score') or 0) >= 3 else '答错'
        kp = h.get('knowledge_point') or ''
        head = '[第 {0} 题]'.format(idx)
        if diff_label:
            head += '（' + diff_label + '）'
        if kp:
            head += ' 知识点：' + kp
        head += ' 得分：{0}/5（{1}）'.format(h.get('score') if h.get('score') is not None else '-', verdict)
        print('\n' + head)
        print('题目：' + str(h.get('question') or ''))
        print('你的回答：' + str(h.get('user_answer') or '（未作答）'))
        fb = str(h.get('feedback') or '').strip()
        if fb:
            print('点评：' + fb)
        gaps = h.get('gaps') or []
        if gaps:
            print('不足分析：')
            for g in gaps:
                print('  - ' + str(g))
        expl = str(h.get('explanation') or '').strip()
        if expl:
            print('解析：' + expl)
        ref = str(h.get('reference') or '').strip()
        if ref:
            print('参考答案：' + ref)

    return 0


_INTERVIEW_TOPIC_LABEL = {'c': 'C 语言', 'stm32': '嵌入式软件', 'mix': '综合'}
_INTERVIEW_DIFF_LABEL = {'easy': '基础', 'medium': '进阶', 'hard': '深入'}


def interview_history_cmd(args):
    db.init_db(args.db)
    rows = db.list_interview_history(db_path=args.db)
    if not rows:
        print('暂无模拟面试历史记录。')
        return 0

    correct_filter = getattr(args, 'correct', 'all')
    if correct_filter == 'correct':
        rows = [r for r in rows if r['correct']]
    elif correct_filter == 'wrong':
        rows = [r for r in rows if not r['correct']]

    limit = getattr(args, 'limit', None)
    if limit and limit > 0:
        rows = rows[:limit]

    if not rows:
        print('（该筛选条件下无历史记录。）')
        return 0

    total = len(rows)
    correct_count = sum(1 for r in rows if r['correct'])
    wrong_count = total - correct_count

    print('\n=== 模拟面试历史（共 {0} 题：答对 {1}，答错 {2}）===\n'.format(total, correct_count, wrong_count))

    headers = ['ID', '知识点', '得分', '结果', '难度', '范围', '日期', '题目']
    table_rows = []
    for r in rows:
        topic_label = _INTERVIEW_TOPIC_LABEL.get(r['topic'], r['topic'] or '-')
        diff_label = _INTERVIEW_DIFF_LABEL.get(r['difficulty'], r['difficulty'] or '-')
        verdict = '答对' if r['correct'] else '答错'
        score = '{0}/5'.format(r['score']) if r['score'] is not None else '-'
        date_str = (r['created_at'] or '')[:10] or '-'
        table_rows.append([
            str(r['id']),
            r['knowledge_point'] or '-',
            score,
            verdict,
            diff_label,
            topic_label,
            date_str,
            r['question'],
        ])
    print(_render_table(headers, table_rows, max_widths=[None, None, None, None, None, None, None, 44]))

    if getattr(args, 'detail', False):
        print('\n【详情】')
        for r in rows:
            verdict = '答对' if r['correct'] else '答错'
            print('\n#{0} [{1}] {2}（{3}/5）'.format(
                r['id'], verdict, r['knowledge_point'] or '-',
                r['score'] if r['score'] is not None else '-'))
            print('题目：' + r['question'])
            print('你的回答：' + (r['user_answer'] or '（未作答）'))
            if r['reference']:
                print('参考要点：' + r['reference'])
    return 0


_FUSION_QTYPE_LABEL = {'choice': '单选', 'multi': '多选', 'fill': '填空', 'judge': '判断', 'qa': '问答'}


def _card_matches_strength(card, tag):
    """判断单张卡片（dict）是否匹配某个擅长点标签（标签 + 题目/答案关键词模糊匹配）。"""
    kws = {str(tag).strip()}
    for k in re.split(r'[\s,，、/]+', str(tag)):
        k = k.strip()
        if len(k) >= 2:
            kws.add(k)
    kws_lower = [k.lower() for k in kws if k]
    text = ' '.join([
        str(card.get('question') or ''),
        str(card.get('answer') or ''),
        ' '.join(card.get('tags') or []),
    ]).lower()
    return any(kw in text for kw in kws_lower)


def _cards_for_strength(tag, cards):
    """按擅长点标签匹配相关卡片（标签 + 题目/答案关键词模糊匹配）。"""
    return [c for c in cards if _card_matches_strength(c, tag)]


def _strengths_for_card(card, strengths):
    """按卡片内容过滤出真正相关的擅长点（避免把无关擅长点如 ADC 错误套到 I2S 卡片上）。"""
    result = []
    for s in (strengths or []):
        tag = None
        if isinstance(s, dict):
            tag = str(s.get('tag') or '').strip()
        elif isinstance(s, str):
            tag = s.strip()
        if tag and _card_matches_strength(card, tag):
            result.append(s)
    return result


def _weaknesses_for_card(card, weaknesses):
    """按卡片内容过滤出真正相关的薄弱点标签（避免把无关薄弱点如 ADC 错误套到 I2S 卡片上）。"""
    tags = []
    for w in (weaknesses or []):
        tag = str(w.get('tag') or '').strip() if isinstance(w, dict) else str(w).strip()
        if tag and _card_matches_strength(card, tag):
            tags.append(tag)
    return tags


def _row_to_card_dict(r):
    """把 get_due_cards 返回的 tuple 转成 dict（question/answer/tags 等），供融合出题与匹配用。"""
    card_id, question, answer, examples, files, tags, subject, direction, created_at, updated_at, ease, interval, repetition, next_review = r
    return {
        'id': card_id,
        'question': question,
        'answer': answer,
        'examples': examples,
        'files': files,
        'tags': (tags or '').split(',') if tags else [],
        'subject': subject,
        'direction': direction,
        'ease': ease,
        'interval': interval,
        'repetition': repetition,
        'next_review': next_review,
    }


def fusion_cmd(args):
    """融合题训练：从等级≥5 的擅长点关联知识卡，跨知识点融合出题。"""
    db.init_db(args.db)
    if not llm.is_configured():
        print('错误：融合题功能需要配置 LLM。请设置 MNEMOSYNE_LLM_API_KEY 或写入 config.json。')
        return 1

    strengths = [s for s in db.get_strengths(args.db) if int(s.get('level') or 0) >= 5]
    if not strengths:
        print('暂无等级≥5的擅长点，无法出融合题。')
        print('可先在 `mnemosyne review` 中答对相关题，把擅长点等级累积到 5 级以上。')
        return 0

    all_cards = db.list_cards(args.db)
    if len(all_cards) < 2:
        print('复习卡库卡片不足 2 张，无法融合出题。请先导入笔记或添加卡片。')
        return 0

    # 预筛选：每个擅长点需要至少 2 张相关卡才能融合
    usable = []
    for s in strengths:
        related = _cards_for_strength(s['tag'], all_cards)
        if len(related) >= 2:
            usable.append({'strength': s, 'related': related})
    if not usable:
        print('擅长点相关卡片不足 2 张，无法融合出题。请先导入更多笔记或添加卡片。')
        return 0

    num = args.num or 10
    print('\n=== 融合题训练（共 {0} 题）==='.format(num))
    print('擅长点（等级≥5）：' + '、'.join('{0}（{1}级）'.format(u['strength']['tag'], u['strength'].get('level')) for u in usable))
    print('题型：单选 / 多选 / 填空 / 判断 / 问答')
    print('规则：答对擅长点 +1 级，答错 -1 级（最低降到 5 级）。\n')

    # 题型均匀轮转并随机打乱顺序（保证 5 种题型尽量平均出现）
    all_qtypes = ['choice', 'multi', 'fill', 'judge', 'qa']
    qtypes = (all_qtypes * ((num + 4) // 5))[:num]
    random.shuffle(qtypes)

    total_correct = 0
    completed = 0
    quit_early = False
    for i in range(1, num + 1):
        if not usable:
            break
        entry = usable[(i - 1) % len(usable)]
        tag = entry['strength']['tag']
        level = int(entry['strength'].get('level') or 0)
        pool = entry['related']
        n_pick = min(3, len(pool))
        picked = random.sample(pool, n_pick)

        qtype = qtypes[i - 1]
        past = db.get_fusion_history(db_path=args.db)
        try:
            fq = llm.generate_fusion_question(tag, level, picked, qtype, past)
        except Exception as e:
            print('[{0}/{1}] [AI 出融合题失败] {2}'.format(i, num, str(e)))
            continue
        if not fq:
            print('[{0}/{1}] AI 出题失败，跳过。'.format(i, num))
            continue

        qtype_label = _FUSION_QTYPE_LABEL.get(qtype, qtype)
        print('\n' + '=' * 50)
        print('[{0}/{1}] 融合题 · {2} · 擅长点「{3}」（{4}级）'.format(i, num, qtype_label, tag, level))
        if fq.get('knowledge_points'):
            print('涉及知识点：' + ' + '.join(fq['knowledge_points']))
        print(fq['question'])
        if fq.get('options'):
            for j, opt in enumerate(fq['options']):
                print('  {0}. {1}'.format(chr(ord('A') + j), opt))

        correct = False
        user_answer = ''
        if qtype in ('choice', 'multi', 'judge'):
            if qtype == 'choice':
                prompt = '你的选择（A/B/C/D）：'
            elif qtype == 'multi':
                prompt = '你的选择（多个字母，如 ABD）：'
            else:
                prompt = '你的判断（对/错）：'
            raw = input(prompt)
            if _is_quit(raw):
                quit_early = True
                break
            raw = raw.strip().upper()
            user_answer = raw
            if qtype == 'choice':
                correct = bool(raw) and raw == str(fq.get('correct') or '').strip().upper()
            elif qtype == 'multi':
                expect = set(str(fq.get('correct') or '').strip().upper())
                got = set(raw) if raw else set()
                correct = bool(got) and got == expect and got <= set('ABCD')
            else:
                norm = {'对': '对', '正确': '对', 'T': '对', 'TRUE': '对', '1': '对', 'Y': '对',
                        '错': '错', '错误': '错', 'F': '错', 'FALSE': '错', '0': '错', 'N': '错'}
                correct = norm.get(raw, raw) == str(fq.get('correct') or '').strip()
        else:
            # fill / qa：用 LLM 判分
            raw = input('你的答案：')
            if _is_quit(raw):
                quit_early = True
                break
            raw = raw.strip()
            user_answer = raw
            if not raw:
                correct = False
            else:
                try:
                    score, feedback = llm.evaluate_answer(fq['question'], fq.get('answer') or '', raw)
                except Exception as e:
                    print('[AI 判分失败] ' + str(e))
                    score, feedback = None, None
                if score is not None:
                    print('AI 评分：{0}/5'.format(score))
                    if feedback:
                        print('反馈：' + feedback)
                    correct = score >= 3
                else:
                    correct = False

        if correct:
            total_correct += 1
            new_level = min(10, level + 1)
            entry['strength']['level'] = new_level
            db.bump_strength_level(tag, True, args.db)
            print('回答正确！擅长点「{0}」等级 +1 → {1} 级。'.format(tag, new_level))
        else:
            print('回答错误，融合题答错降级。')
            if level > 5:
                new_level = level - 1
                db.set_strength_level(tag, new_level, args.db)
                entry['strength']['level'] = new_level
                print('擅长点「{0}」等级 -1 → {1} 级。'.format(tag, new_level))
            else:
                print('擅长点「{0}」保持 5 级（最低 5 级，不再降低）。'.format(tag))

        # 答案分析：无论对错都展示
        if qtype in ('choice', 'multi'):
            letters = sorted(set(str(fq.get('correct') or '').strip().upper()))
            opts = fq.get('options') or []
            shown = False
            for letter in letters:
                idx = ord(letter) - ord('A')
                if 0 <= idx < len(opts):
                    if not shown:
                        print('答案分析（正确选项）：')
                        shown = True
                    print('  {0}. {1}'.format(letter, opts[idx]))
            if fq.get('answer'):
                _print_explanation(fq['answer'])
        elif qtype == 'judge':
            print('答案分析：' + str(fq.get('correct') or ''))
            if fq.get('answer'):
                _print_explanation(fq['answer'])
        else:
            # fill / qa
            print('答案分析：' + str(fq.get('answer') or '（无）'))

        db.record_fusion_question(tag, fq['question'], fq.get('answer') or fq.get('correct') or '', qtype, correct, args.db)
        completed += 1

    print('\n' + '=' * 50)
    if quit_early:
        print('已提前退出融合题训练，已完成 {0} 题。'.format(completed))
    print('融合题训练结束：答对 {0} / {1} 题。'.format(total_correct, completed))
    print('可用 `mnemosyne profile show` 查看擅长点最新等级。')
    return 0


def export_cmd(args):
    db.init_db(args.db)
    out = args.out or 'mnemosyne_export.json'
    db.export_db(out, args.db)
    print('Exported to {0}'.format(out))


def show_cmd(args):
    db.init_db(args.db)
    cards = db.list_cards(args.db, getattr(args, 'subject', None), getattr(args, 'direction', None))
    if not cards:
        print('No cards found.')
        return 0
    for card in cards:
        print('---')
        print(f"ID: {card['id']}")
        print(f"Question: {card['question']}")
        print(f"Answer: {card['answer']}")
        print(f"Subject: {card.get('subject')}")
        print(f"Direction: {card.get('direction')}")
        print(f"Examples: {card.get('examples')}")
        print(f"Tags: {card.get('tags')}")
        print(f"Next review: {card.get('next_review')}")
        print(f"Ease: {card.get('ease')}")
        print(f"Interval: {card.get('interval')}")
        print(f"Repetition: {card.get('repetition')}")
    return 0


def profile_set_cmd(args):
    db.init_db(args.db)
    db.set_profile(args.name, args.difficulty, args.study_hours, args.notes, args.skills, getattr(args, 'projects', None), args.db)
    print('Profile set: name={0} difficulty={1} study_hours={2}'.format(args.name, args.difficulty, args.study_hours))


def _display_width(s):
    """计算字符串在终端中的显示宽度（中文等全角字符按 2 计）。"""
    w = 0
    for ch in s:
        w += 2 if unicodedata.east_asian_width(ch) in ('F', 'W') else 1
    return w


def _pad_cell(s, width):
    """按显示宽度右侧补空格到指定宽度。"""
    return s + ' ' * max(0, width - _display_width(s))


def _wrap(text, width):
    """按显示宽度折行（中文等全角字符按 2 计）。"""
    lines = []
    for raw_line in text.split('\n'):
        if _display_width(raw_line) <= width:
            lines.append(raw_line)
            continue
        cur = ''
        cur_w = 0
        for ch in raw_line:
            chw = 2 if unicodedata.east_asian_width(ch) in ('F', 'W') else 1
            if cur_w + chw > width:
                lines.append(cur)
                cur = ''
                cur_w = 0
            cur += ch
            cur_w += chw
        if cur:
            lines.append(cur)
    return lines


def _render_table(headers, rows, max_widths=None):
    """渲染 ASCII 表格。headers: List[str]，rows: List[List[str]]（单元格可含换行）。

    max_widths：每列最大显示宽度（超过则自动折行），None 表示不限制。
    """
    ncols = len(headers)
    if max_widths is None:
        max_widths = [None] * ncols

    # 预处理：对设置了 max_width 的列按显示宽度折行
    processed = []
    for row in rows:
        new_row = []
        for j, cell in enumerate(row):
            text = str(cell)
            mw = max_widths[j]
            if mw:
                wrapped = []
                for raw in text.split('\n'):
                    wrapped.extend(_wrap(raw, mw))
                new_row.append('\n'.join(wrapped))
            else:
                new_row.append(text)
        processed.append(new_row)

    cell_lines = [[cell.split('\n') for cell in row] for row in processed]
    widths = [_display_width(h) for h in headers]
    for r in cell_lines:
        for i, lines in enumerate(r):
            for ln in lines:
                widths[i] = max(widths[i], _display_width(ln))

    def border():
        return '+' + '+'.join('-' * (w + 2) for w in widths) + '+'

    def render_line(r, idx):
        parts = []
        for j in range(ncols):
            lines = r[j]
            text = lines[idx] if idx < len(lines) else ''
            parts.append(' ' + _pad_cell(text, widths[j]) + ' ')
        return '|' + '|'.join(parts) + '|'

    def render_row(r):
        n = max(len(lines) for lines in r)
        return '\n'.join(render_line(r, i) for i in range(n))

    out = [border(), render_line([[h] for h in headers], 0), border()]
    for r in cell_lines:
        out.append(render_row(r))
    out.append(border())
    return '\n'.join(out)


def _parse_sections(text):
    """把 '##标题\n内容' 解析成 [(标题, 内容)]，忽略空行。"""
    result = []
    cur_title = None
    cur_lines = []

    def flush():
        if cur_title is not None:
            result.append((cur_title, '\n'.join(cur_lines).strip()))

    for line in str(text or '').splitlines():
        if line.startswith('##'):
            flush()
            cur_title = line[2:].strip()
            cur_lines = []
        elif line.strip():
            cur_lines.append(line.strip())
    flush()
    return result


def profile_show_cmd(args):
    db.init_db(args.db)
    p = db.get_profile(args.db)
    if not p:
        print('No profile set')
        return

    print('\n【基本画像】')
    base_rows = [
        ['ID', str(p.get('id'))],
        ['姓名', str(p.get('name') or '')],
        ['难度', str(p.get('difficulty') or '')],
        ['每日学习时长(小时)', str(p.get('study_hours_per_day'))],
        ['备注', str(p.get('notes') or '')],
        ['更新时间', str(p.get('updated_at') or '')],
    ]
    print(_render_table(['字段', '值'], base_rows))

    if p.get('skills'):
        print('\n【专业技能】')
        rows = [[title, content] for title, content in _parse_sections(p.get('skills'))]
        print(_render_table(['分类', '技能'], rows))

    if p.get('projects'):
        print('\n【项目经验】')
        proj_rows = []
        for title, content in _parse_sections(p.get('projects')):
            if '|' in title:
                name, rest = title.split('|', 1)
                proj_rows.append([name.strip(), rest.strip(), content])
            else:
                proj_rows.append([title, '', content])
        print(_render_table(['项目', '说明', '描述'], proj_rows, max_widths=[None, None, 44]))

    weaknesses = db.get_weaknesses(args.db)
    if weaknesses:
        print('\n【薄弱点】（等级最低的一批，答对等级 +1 提升后自动脱离）')
        rows = [[str(w.get('tag')), '{0}/10'.format(w.get('level') or 0)] for w in weaknesses]
        print(_render_table(['薄弱点', '等级'], rows))

    strengths = db.get_strengths(args.db)
    if strengths:
        print('\n【擅长点】（等级 1-10：答对相关题 +1，答错 -1，降到 0 自动移除）')
        rows = [[str(w.get('tag')), '{0}/10'.format(w.get('level') or 0)] for w in strengths]
        print(_render_table(['擅长点', '等级'], rows))

    s = db.get_stats(args.db)
    print('\n【学习统计】')
    stat_rows = [
        ['卡片总数', str(s['total_cards'])],
        ['今日到期', str(s['due_cards'])],
        ['累计复习', '{0} 次'.format(s['review_count'])],
        ['最近复习', str(s['last_review'] or '暂无')],
        ['已掌握(间隔≥21天)', str(s['mastered_cards'])],
    ]
    print(_render_table(['指标', '值'], stat_rows))


def subject_list_cmd(args):
    db.init_db(args.db)
    subjects = db.list_subjects(args.db)
    if not subjects:
        print('暂无分区。')
        return 0
    print('学科分区：')
    for s in subjects:
        print('  {0}  卡片 {1}  今日到期 {2}'.format(s['name'], s['total_cards'], s['due_cards']))
        if s.get('description'):
            print('      ' + s['description'])
    return 0


def subject_add_cmd(args):
    db.init_db(args.db)
    db.add_subject(args.name, args.desc, args.db)
    print('已添加分区：{0}'.format(args.name))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog='mnemosyne')
    sp = p.add_subparsers(dest='cmd')

    p_add = sp.add_parser('add')
    p_add.add_argument('--q', help='question (manual mode)')
    p_add.add_argument('--a', help='answer (manual mode)')
    p_add.add_argument('--topic', help='topic: let AI generate a question and grade your answer (requires LLM)')
    p_add.add_argument('--example', action='append')
    p_add.add_argument('--file', action='append', help='path to a file to attach (can be used multiple times)')
    p_add.add_argument('--tags')
    p_add.add_argument('--subject', help='学科分区（如 英语/嵌入式/数学）')
    p_add.add_argument('--direction', help='方向（学科下的二级分类，如 编程语言/MCU）')
    p_add.add_argument('--db')
    p_add.set_defaults(func=add_cmd)

    p_import = sp.add_parser('import')
    p_import.add_argument('--file', required=True, help='path to a markdown (.md) note file')
    p_import.add_argument('--tags')
    p_import.add_argument('--subject', help='学科分区；不填时从文件所在目录名推断')
    p_import.add_argument('--direction', help='方向；不填时从文件所在目录推断')
    p_import.add_argument('--db')
    p_import.set_defaults(func=import_cmd)

    p_sync = sp.add_parser('sync')
    p_sync.add_argument('--file', required=True, help='path to a markdown (.md) note file')
    p_sync.add_argument('--tags')
    p_sync.add_argument('--subject', help='学科分区；不填时从文件所在目录名推断')
    p_sync.add_argument('--direction', help='方向；不填时从文件所在目录推断')
    p_sync.add_argument('--db')
    p_sync.set_defaults(func=sync_cmd)

    p_list = sp.add_parser('list')
    p_list.add_argument('--subject', help='按分区筛选')
    p_list.add_argument('--direction', help='按方向筛选')
    p_list.add_argument('--db')
    p_list.set_defaults(func=list_cmd)

    p_review = sp.add_parser('review')
    p_review.add_argument('--db')
    p_review.add_argument('--subject', help='仅复习指定分区')
    p_review.add_argument('--direction', help='仅复习指定方向')
    p_review.add_argument('--no-llm', action='store_true', help='disable LLM and use local interactive review')
    p_review.add_argument('--type', choices=['choice', 'fill'], help='question type: choice / fill (default: interactive selection)')
    p_review.set_defaults(func=review_cmd)

    p_interview = sp.add_parser('interview')
    p_interview.add_argument('--num', type=int, default=6, help='面试题数（默认 6）')
    p_interview.add_argument('--topic', choices=['c', 'stm32', 'mix'], default='mix', help='面试范围（默认 mix）')
    p_interview.add_argument('--db')
    p_interview.set_defaults(func=interview_cmd)

    p_fusion = sp.add_parser('fusion', help='融合题训练：等级≥5 的擅长点跨知识点综合出题（单选/多选/填空/判断/问答）')
    p_fusion.add_argument('--num', type=int, default=10, help='融合题数量（默认 10）')
    p_fusion.add_argument('--db')
    p_fusion.set_defaults(func=fusion_cmd)

    p_interview_sub = p_interview.add_subparsers(dest='interview_cmd')
    p_ihist = p_interview_sub.add_parser('history', help='查看模拟面试历史题目')
    p_ihist.add_argument('--db')
    p_ihist.add_argument('--correct', choices=['all', 'correct', 'wrong'], default='all', help='按对错筛选（all/correct/wrong）')
    p_ihist.add_argument('--limit', type=int, default=100, help='最多显示条数（默认 100）')
    p_ihist.add_argument('--detail', action='store_true', help='同时显示你的回答与参考要点')
    p_ihist.set_defaults(func=interview_history_cmd)

    p_export = sp.add_parser('export')
    p_export.add_argument('--db')
    p_export.add_argument('--out')
    p_export.set_defaults(func=export_cmd)

    p_show = sp.add_parser('show')
    p_show.add_argument('--subject', help='按分区筛选')
    p_show.add_argument('--direction', help='按方向筛选')
    p_show.add_argument('--db')
    p_show.set_defaults(func=show_cmd)

    # subject subcommands（学科分区：英语 / 嵌入式 / 数学 ...）
    p_subject = sp.add_parser('subject', help='学科分区管理')
    p_subject_sub = p_subject.add_subparsers(dest='subject_cmd')
    p_subject_list = p_subject_sub.add_parser('list', help='列出所有分区及统计')
    p_subject_list.add_argument('--db')
    p_subject_list.set_defaults(func=subject_list_cmd)
    p_subject_add = p_subject_sub.add_parser('add', help='新建分区')
    p_subject_add.add_argument('--name', required=True, help='分区名')
    p_subject_add.add_argument('--desc', help='分区描述')
    p_subject_add.add_argument('--db')
    p_subject_add.set_defaults(func=subject_add_cmd)

    # profile subcommands
    p_profile = sp.add_parser('profile')
    p_profile_sub = p_profile.add_subparsers(dest='profile_cmd')
    p_profile_set = p_profile_sub.add_parser('set')
    p_profile_set.add_argument('--name', required=True)
    p_profile_set.add_argument('--difficulty', choices=['easy','normal','hard'], default='normal')
    p_profile_set.add_argument('--study-hours', type=float, default=1.0)
    p_profile_set.add_argument('--notes')
    p_profile_set.add_argument('--skills', help='专业技能（多行/分号分隔，可标注熟练度，用于面试出题）')
    p_profile_set.add_argument('--projects', help='项目经验（多行文本，用于面试出题）')
    p_profile_set.add_argument('--db')
    p_profile_set.set_defaults(func=profile_set_cmd)

    p_profile_show = p_profile_sub.add_parser('show')
    p_profile_show.add_argument('--db')
    p_profile_show.set_defaults(func=profile_show_cmd)

    return p


def main(argv=None):
    # 兼容 Windows GBK 控制台：遇到无法编码的字符（如 emoji）用 ? 替代，避免打印崩溃
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except Exception:
            pass
    if argv is None:
        argv = sys.argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, 'func'):
        parser.print_help()
        return 1
    return args.func(args)

if __name__ == '__main__':
    main()
