#include "validation.h"

#include <cstdarg>
#include <cstdio>
#if defined(SHADERLAB_BUCK)
#include <xplat/graphics/igl/public/src/igl/Core.h>
#else
#include <igl/Core.h> // @manual
#endif
#include <map>
#include <mutex>

namespace shaderlab::validation {

namespace {

struct CaptureState {
  std::mutex mutex;
  std::vector<Entry> entries;
  std::map<std::string, size_t> index;
  int errors = 0;
  int warnings = 0;
  bool verbose = false;
};

CaptureState& captureState() {
  // Vulkan log callbacks may outlive normal static-object teardown.
  static auto* capture = new CaptureState;
  return *capture;
}

std::string normalizeKey(const std::string& s) {
  const auto isHex = [](char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
  };
  std::string normalized;
  normalized.reserve(s.size());
  for (size_t i = 0; i < s.size();) {
    if (s[i] == '0' && s.size() - i >= 3 && s[i + 1] == 'x' && isHex(s[i + 2])) {
      normalized += "0x*";
      i += 2;
      while (i < s.size() && isHex(s[i])) {
        ++i;
      }
    } else {
      normalized.push_back(s[i++]);
    }
  }
  return normalized;
}

void record(std::string msg) {
  // strip leading newlines and the IGL prefix
  size_t p = msg.find_first_not_of("\n\r ");
  if (p != std::string::npos) {
    msg.erase(0, p);
  }
  bool isError = false;
  if (msg.rfind("ERROR:", 0) == 0) {
    isError = true;
    msg.erase(0, 6);
  } else if (msg.rfind("PERFORMANCE:", 0) == 0) {
    msg.erase(0, 12);
  }
  p = msg.find_first_not_of("\n\r ");
  if (p != std::string::npos) {
    msg.erase(0, p);
  }
  if (msg.rfind("Validation layer:", 0) == 0) {
    msg.erase(0, 17);
    p = msg.find_first_not_of("\n\r ");
    if (p != std::string::npos) {
      msg.erase(0, p);
    }
  }
  while (!msg.empty() && (msg.back() == '\n' || msg.back() == ' ')) {
    msg.pop_back();
  }
  const std::string key = normalizeKey(msg);
  auto& capture = captureState();
  std::lock_guard<std::mutex> lock(capture.mutex);
  (isError ? capture.errors : capture.warnings)++;
  const auto it = capture.index.find(key);
  if (it == capture.index.end()) {
    capture.index[key] = capture.entries.size();
    capture.entries.push_back({msg, 1, isError});
  } else {
    capture.entries[it->second].count++;
  }
}

int handler(IGLLogLevel level, const char* format, va_list ap) {
  va_list copy;
  va_copy(copy, ap);
  const int needed = vsnprintf(nullptr, 0, format, copy);
  va_end(copy);
  std::string msg;
  if (needed > 0) {
    msg.resize(static_cast<size_t>(needed) + 1);
    va_copy(copy, ap);
    vsnprintf(msg.data(), msg.size(), format, copy);
    va_end(copy);
    msg.resize(static_cast<size_t>(needed));
  }
  const bool isValidation = msg.find("Validation layer:") != std::string::npos;
  if (isValidation) {
    record(msg);
    fprintf(stderr, "[validation] %s\n", msg.c_str());
    return needed;
  }
  if (level != IGLLogInfo || captureState().verbose) {
    fprintf(stderr,
            "[igl%s] %s",
            level == IGLLogError ? " error" : (level == IGLLogWarning ? " warning" : ""),
            msg.c_str());
    if (msg.empty() || msg.back() != '\n') {
      fputc('\n', stderr);
    }
  }
  return needed;
}

} // namespace

void install(bool verbose) {
  captureState().verbose = verbose;
  IGLLogSetHandler(&handler);
}

Summary summary() {
  auto& capture = captureState();
  std::lock_guard<std::mutex> lock(capture.mutex);
  return Summary{
      .errors = capture.errors, .warnings = capture.warnings, .messages = capture.entries};
}

} // namespace shaderlab::validation
