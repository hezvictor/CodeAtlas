import test from "node:test";
import assert from "node:assert/strict";

import {
  testdataBlocksSubmit,
  testdataNeedsWarning,
  testdataStatusLabel,
  testdataSubmitHint,
} from "./testdata";

test("测试数据状态驱动详情页文案与提交拦截", () => {
  assert.equal(testdataStatusLabel("missing"), "无测试数据");
  assert.equal(testdataStatusLabel("unverified"), "测试数据未校验");
  assert.equal(testdataStatusLabel("invalid"), "测试数据校验失败");
  assert.equal(testdataStatusLabel("verified"), "测试数据已校验");
  assert.equal(testdataStatusLabel("manual"), "人工测试数据");
  assert.equal(testdataStatusLabel("unknown"), "");
});

test("无数据/校验失败/校验中禁止提交，未校验只警告", () => {
  assert.equal(testdataBlocksSubmit("missing"), true);
  assert.equal(testdataBlocksSubmit("invalid"), true);
  assert.equal(testdataBlocksSubmit("verifying"), true);
  assert.equal(testdataBlocksSubmit("unverified"), false);
  assert.equal(testdataBlocksSubmit("verified"), false);
  assert.equal(testdataNeedsWarning("unverified"), true);
  assert.equal(testdataNeedsWarning("verified"), false);
});

test("提交提示覆盖各个不可用状态", () => {
  assert.match(testdataSubmitHint("missing"), /没有测试数据/);
  assert.match(testdataSubmitHint("invalid"), /校验未通过/);
  assert.match(testdataSubmitHint("verifying"), /正在校验/);
  assert.match(testdataSubmitHint("unverified"), /可能不准确/);
  assert.equal(testdataSubmitHint("verified"), "");
});
