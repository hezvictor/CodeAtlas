/**
 * problem-form.ts：证明题目表单在提交前的归一化——文本 trim、标签拆分去重、
 * 语言去重，同时保留样例与未处理字段。
 */
import test from "node:test";
import assert from "node:assert/strict";

import { normalizeProblemForm, type ProblemFormValues } from "./problem-form";

function form(overrides: Partial<ProblemFormValues> = {}): ProblemFormValues {
  return {
    title: "  A + B  ",
    difficulty: " 简单 ",
    tags: " 数学, 数学, 输入输出 ",
    statement: " 题面 ",
    input_description: " 输入 ",
    output_description: " 输出 ",
    examples: [{ input: "1 2", output: "3" }],
    constraints: " 1 ≤ n ≤ 100 ",
    supported_languages: ["cpp", "cpp", "python"],
    ...overrides,
  };
}

test("文本字段全部 trim，标签按逗号拆分并去重", () => {
  const result = normalizeProblemForm(form());
  assert.equal(result.title, "A + B");
  assert.equal(result.difficulty, "简单");
  assert.equal(result.statement, "题面");
  assert.equal(result.input_description, "输入");
  assert.equal(result.output_description, "输出");
  assert.equal(result.constraints, "1 ≤ n ≤ 100");
  assert.deepEqual(result.tags, ["数学", "输入输出"]);
});

test("支持语言去重且保留第一次出现的顺序", () => {
  assert.deepEqual(
    normalizeProblemForm(form({ supported_languages: ["python", "cpp", "python", "java"] })).supported_languages,
    ["python", "cpp", "java"],
  );
});

test("空字符串语言项被丢弃，但纯空白项会保留（实现现状，见报告）", () => {
  // 与文本字段不同，supported_languages 只做真假过滤，没有 trim。
  assert.deepEqual(
    normalizeProblemForm(form({ supported_languages: ["", "cpp", "  "] })).supported_languages,
    ["cpp", "  "],
  );
});

test("样例与其它字段原样保留，不被 trim 或改写", () => {
  const examples = [{ input: "  a  ", output: "  b  " }];
  const result = normalizeProblemForm(form({ examples }));
  assert.deepEqual(result.examples, examples);
});

test("全是空白/逗号的表单归一化为空标签与空文本", () => {
  const result = normalizeProblemForm(
    form({
      title: "   ",
      difficulty: "  ",
      tags: " , ,, ",
      statement: "",
      input_description: " ",
      output_description: "\n",
      examples: [],
      constraints: "\t",
      supported_languages: [],
    }),
  );
  assert.equal(result.title, "");
  assert.equal(result.difficulty, "");
  assert.deepEqual(result.tags, []);
  assert.deepEqual(result.supported_languages, []);
  assert.deepEqual(result.examples, []);
});

test("标签中的连续逗号不会产生空项", () => {
  const result = normalizeProblemForm(form({ tags: "数组,,贪心,   ,模拟" }));
  assert.deepEqual(result.tags, ["数组", "贪心", "模拟"]);
});

test("归一化结果包含 payload 需要的全部字段", () => {
  const result = normalizeProblemForm(form());
  assert.deepEqual(Object.keys(result).sort(), [
    "constraints",
    "difficulty",
    "examples",
    "input_description",
    "output_description",
    "statement",
    "supported_languages",
    "tags",
    "title",
  ]);
});
