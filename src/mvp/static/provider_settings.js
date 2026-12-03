"use strict";

const endpoint = "/api/v1/providers";
const forms = Array.from(document.querySelectorAll("form[data-provider]"));
const initialStatus = document.querySelector("#load-status");
const modelDefaults = {
  deepseek: ["https://api.deepseek.com", "deepseek-chat"],
  "openai-compatible": ["https://api.openai.com/v1", ""],
};

async function request(path = "", method = "GET", payload) {
  const options = { method, credentials: "same-origin", cache: "no-store" };
  if (payload) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(endpoint + path, options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = result.message || result.detail;
    throw new Error(typeof message === "string" ? message : "接口设置请求失败，请重试。");
  }
  return result;
}

function feedback(form, message, state = "") {
  const output = form.querySelector(".feedback");
  output.textContent = message;
  output.dataset.state = state;
}

function showStatus(form, status) {
  const controls = form.elements;
  const secret = form.querySelector('input[type="password"]');
  const account = form.querySelector(".credential");
  const provider = form.dataset.provider;
  if (provider === "llm" && status.editable) {
    const modelProvider = status.provider === "openai-compatible" ? status.provider : "deepseek";
    const [base, model] = modelDefaults[modelProvider];
    controls.provider.value = modelProvider;
    controls.base_url.value = status.base_url || base;
    controls.model.value = status.model || model;
  }
  if (provider === "apify") {
    controls.max_total_charge_usd.value = status.max_total_charge_usd;
  }
  secret.value = "";
  if (!status.editable) {
    account.textContent = "当前由服务器代理管理。";
  } else if (status.credential_source === "environment") {
    account.textContent = status.configured ? "正在使用服务器环境变量。" : "请检查服务器环境变量。";
  } else {
    account.textContent = status.api_key_configured ? "已保存密钥。" : "尚未配置密钥。";
  }
  form.dataset.editable = String(status.editable);
  form.querySelector("fieldset").disabled = !status.editable && !status.configured;
  form.querySelector("button[type=submit]").disabled = !status.editable;
  form.querySelector('[data-action="test"]').disabled = !status.configured || !status.testable;
  form.querySelector('[data-action="clear"]').disabled = !status.editable || !status.api_key_configured;
  for (const input of form.querySelectorAll("input, select")) {
    input.disabled = !status.editable;
  }
}

async function run(form, action, payload) {
  const controls = form.querySelector("fieldset");
  controls.disabled = true;
  const providerPath = "/" + form.dataset.provider;
  feedback(form, "处理中…");
  try {
    if (action === "test") {
      const result = await request(providerPath + "/test", "POST");
      feedback(form, result.message, result.ok ? "success" : "error");
    } else {
      const result = action === "clear"
        ? await request(providerPath + "/secret", "DELETE")
        : await request(providerPath, "PUT", payload);
      showStatus(form, result);
      const message = action === "clear" ? "已清除本地密钥。" : "配置已保存。";
      feedback(form, message, "success");
    }
  } catch (error) {
    feedback(form, error.message || "请求失败，请重试。", "error");
  } finally {
    controls.disabled = false;
  }
}

for (const form of forms) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (form.dataset.editable !== "true") return;
    const payload = Object.fromEntries(new FormData(form));
    const secretName = form.querySelector('input[type="password"]').name;
    if (!payload[secretName]) delete payload[secretName];
    if (payload.max_total_charge_usd) payload.max_total_charge_usd = Number(payload.max_total_charge_usd);
    if (Object.keys(payload).length === 0) {
      feedback(form, "请填写要保存的密钥。", "error");
      return;
    }
    run(form, "save", payload);
  });
  for (const button of form.querySelectorAll("[data-action]")) {
    button.addEventListener("click", () => {
      if (button.dataset.action === "clear" && !window.confirm("清除已保存的本地密钥？")) return;
      run(form, button.dataset.action);
    });
  }
}

document.querySelector("#llm-provider").addEventListener("change", (event) => {
  const controls = event.currentTarget.form.elements;
  const [base, model] = modelDefaults[controls.provider.value];
  controls.base_url.value = base;
  controls.model.value = model;
  controls.api_key.value = "";
});

request()
  .then(({ providers }) => {
    for (const form of forms) {
      const status = providers.find(({ id }) => id === form.dataset.provider);
      if (status) showStatus(form, status);
    }
    initialStatus.textContent = "";
  })
  .catch((error) => {
    initialStatus.dataset.state = "error";
    initialStatus.textContent = error.message || "无法读取接口设置。";
  });
