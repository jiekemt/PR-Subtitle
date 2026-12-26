// CSInterface.js —— CEP 桥接的最小实现（不需要引入 Adobe 官方 SDK）
(function (global) {
  "use strict";

  var SystemPath = {
    USER_DATA: "userData",
    COMMON_FILES: "commonFiles",
    MY_DOCUMENTS: "myDocuments",
    APPLICATION: "application",
    EXTENSION: "extension",
    HOST_APPLICATION: "hostApplication"
  };

  function CSInterface() {}

  CSInterface.prototype.getHostEnvironment = function () {
    try {
      return JSON.parse(window.__adobe_cep__.getHostEnvironment());
    } catch (e) {
      return {};
    }
  };

  CSInterface.prototype.evalScript = function (script, callback) {
    if (!callback) { callback = function () {}; }
    if (!window.__adobe_cep__) {
      callback("NO_CEP_BRIDGE");
      return;
    }
    try {
      window.__adobe_cep__.evalScript(script, function (res) {
        callback(res);
      });
    } catch (e) {
      callback("EVAL_ERROR: " + e.message);
    }
  };

  CSInterface.prototype.getSystemPath = function (pathType) {
    try {
      return window.__adobe_cep__.getSystemPath(pathType);
    } catch (e) {
      return "";
    }
  };

  CSInterface.prototype.getExtensionID = function () {
    try {
      return window.__adobe_cep__.getExtensionId();
    } catch (e) {
      return "com.dsh.ausubtitle.panel";
    }
  };

  CSInterface.prototype.addEventListener = function (type, listener, obj) {
    try {
      window.__adobe_cep__.addEventListener(type, listener, obj);
    } catch (e) { /* 老版本 CEP 可能不支持 */ }
  };

  CSInterface.prototype.removeEventListener = function (type, listener, obj) {
    try {
      window.__adobe_cep__.removeEventListener(type, listener, obj);
    } catch (e) {}
  };

  CSInterface.prototype.openURLInDefaultBrowser = function (url) {
    try {
      window.cep.util.openURLInDefaultBrowser(url);
    } catch (e) {}
  };

  global.CSInterface = CSInterface;
  global.SystemPath = SystemPath;
})(window);
