#include <gtest/gtest.h>

#include "npy.h"

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <vector>

namespace shaderlab {
namespace {

class NpyTest : public testing::Test {
 protected:
  void SetUp() override {
    static std::atomic<unsigned> serial{0};
    const auto base = std::filesystem::temp_directory_path();
    for (unsigned attempt = 0; attempt < 100; ++attempt) {
      directory_ =
          base / ("shaderopt-npy-" +
                  std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) +
                  "-" + std::to_string(serial++));
      std::error_code error;
      owned_ = std::filesystem::create_directory(directory_, error);
      if (owned_) {
        return;
      }
      ASSERT_FALSE(error) << error.message();
    }
    FAIL() << "could not create an owned test directory";
  }

  void TearDown() override {
    if (owned_) {
      std::error_code error;
      std::filesystem::remove_all(directory_, error);
      EXPECT_FALSE(error) << error.message();
    }
  }

  [[nodiscard]] std::string file() const {
    return (directory_ / "image.npy").string();
  }

  void writeHeader(const std::string& header,
                   unsigned major = 1,
                   const std::vector<char>& payload = {}) {
    std::ofstream output(file(), std::ios::binary);
    output.write("\x93NUMPY", 6);
    output.put(static_cast<char>(major));
    output.put(0);
    const unsigned lengthBytes = major == 1 ? 2 : 4;
    for (unsigned i = 0; i < lengthBytes; ++i) {
      output.put(static_cast<char>((header.size() >> (8 * i)) & 0xff));
    }
    output.write(header.data(), static_cast<std::streamsize>(header.size()));
    if (!payload.empty()) {
      output.write(payload.data(), static_cast<std::streamsize>(payload.size()));
    }
    ASSERT_TRUE(output.good());
  }

  std::filesystem::path directory_;
  bool owned_ = false;
};

TEST_F(NpyTest, ReadAcceptsDefinedVersionsAndPayload) {
  const std::string header = "{'descr': '<f4', 'fortran_order': False, 'shape': (1, 1, 4), }\n";
  const std::vector<char> payload{
      0, 0, static_cast<char>(0x80), 0x3f, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0};
  for (unsigned major : {1, 2, 3}) {
    writeHeader(header, major, payload);
    const auto image = npyRead(file());
    EXPECT_EQ(image.width, 1u);
    EXPECT_EQ(image.height, 1u);
    EXPECT_EQ(image.data, (std::vector<float>{1.0f, 0.0f, 0.0f, 0.0f}));
  }
}

TEST_F(NpyTest, ReadAcceptsReorderedQuotedFieldsAndEmptyImages) {
  writeHeader(
      "{\"shape\": (0, 3, 4), 'extra': [1, -2.5e3, None], "
      "\"fortran_order\": False, 'descr': '<f4', }\n",
      2);
  const auto image = npyRead(file());
  EXPECT_EQ(image.width, 3u);
  EXPECT_EQ(image.height, 0u);
  EXPECT_TRUE(image.data.empty());
}

TEST_F(NpyTest, ReadRejectsMalformedOrUnsupportedHeaders) {
  for (const auto& header : {
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,4),'shape':(0,1,4)}\n",
           "{'descr':'<f4','shape':(0,1,4)}\n",
           "{'descr':'<f8','fortran_order':False,'shape':(0,1,4)}\n",
           "{'descr':'<f4','fortran_order':True,'shape':(0,1,4)}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,3)}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,-1,4)}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,01,4)}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,4),'extra':012}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,4),'extra':'a\rb'}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,4),'extra':[[1]]}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,4),'extra':[1 2]}\n",
           "{'descr':'<f4','fortran_order':False,'shape':(0,1,4),'extra':1e+}\n",
       }) {
    SCOPED_TRACE(header);
    writeHeader(header);
    EXPECT_THROW(npyRead(file()), std::runtime_error);
  }
}

TEST_F(NpyTest, ReadRejectsOverflowAndOversizedPayloadBeforeAllocation) {
  writeHeader("{'descr':'<f4','fortran_order':False,'shape':(0,4294967296,4)}\n");
  try {
    npyRead(file());
    FAIL() << "dimension overflow was accepted";
  } catch (const std::runtime_error& error) {
    EXPECT_NE(std::string(error.what()).find("uint32"), std::string::npos);
  }
  for (const auto& shape : {"(8193,8192,4)", "(4294967295,4294967295,4)"}) {
    writeHeader("{'descr':'<f4','fortran_order':False,'shape':" + std::string(shape) + "}\n");
    try {
      npyRead(file());
      FAIL() << "oversized payload was accepted";
    } catch (const std::runtime_error& error) {
      EXPECT_NE(std::string(error.what()).find("payload cap"), std::string::npos);
    }
  }
}

TEST_F(NpyTest, ReadEnforcesHeaderCapBeforeReadingPayload) {
  std::string header = "{'descr':'<f4','fortran_order':False,'shape':(0,1,4)}";
  header.resize(65535, ' ');
  header += '\n';
  writeHeader(header, 2);
  EXPECT_TRUE(npyRead(file()).data.empty());
  header.insert(header.end() - 1, ' ');
  writeHeader(header, 2);
  EXPECT_THROW(npyRead(file()), std::runtime_error);
}

TEST_F(NpyTest, ReadRejectsTruncationAndTrailingPayload) {
  const std::string header = "{'descr':'<f4','fortran_order':False,'shape':(1,1,4)}\n";
  writeHeader(header, 1, std::vector<char>(15, 0));
  EXPECT_THROW(npyRead(file()), std::runtime_error);
  writeHeader(header, 1, std::vector<char>(17, 0));
  EXPECT_THROW(npyRead(file()), std::runtime_error);
  std::filesystem::resize_file(file(), 12);
  EXPECT_THROW(npyRead(file()), std::runtime_error);
}

TEST_F(NpyTest, WritePreservesCanonicalBytesAndRejectsShapeMismatch) {
  const NpyImage image{.width = 1, .height = 1, .data = {1.0f, 0.0f, 0.0f, 0.0f}};
  npyWrite(file(), image);
  std::ifstream input(file(), std::ios::binary);
  const std::vector<char> bytes{std::istreambuf_iterator<char>(input),
                                std::istreambuf_iterator<char>()};
  std::string expectedHeader = "{'descr': '<f4', 'fortran_order': False, 'shape': (1, 1, 4), }";
  expectedHeader.resize(117, ' ');
  expectedHeader += '\n';
  std::string expectedPrefix("\x93NUMPY\x01\x00\x76\x00", 10);
  const std::vector<char> expectedPayload{
      0, 0, static_cast<char>(0x80), 0x3f, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0};
  std::vector<char> expected(expectedPrefix.begin(), expectedPrefix.end());
  expected.insert(expected.end(), expectedHeader.begin(), expectedHeader.end());
  expected.insert(expected.end(), expectedPayload.begin(), expectedPayload.end());
  EXPECT_EQ(bytes, expected);
  EXPECT_THROW(npyWrite(file(), NpyImage{.width = 2, .height = 1, .data = image.data}),
               std::runtime_error);
}

} // namespace
} // namespace shaderlab
