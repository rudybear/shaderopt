#include <gtest/gtest.h>

#include "bytes.h"
#include "formats.h"
#include "reflect.h"
#include "scenario.h"

#include <array>
#include <atomic>
#include <bit>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <limits>
#include <span>
#include <spirv/unified1/spirv.h>
#include <stdexcept>
#include <vector>

namespace shaderlab {
namespace {

TEST(AssetBytesTest, UnalignedScalarCopiesPreserveRepresentations) {
  std::array<uint8_t, 6> bytes{0xcc, 0, 0, 0, 0, 0xcc};
  storeBytes(bytes.data() + 1, uint32_t{0x12345678});
  EXPECT_EQ(loadBytes<uint32_t>(bytes.data() + 1), 0x12345678u);
  if constexpr (std::endian::native == std::endian::little) {
    EXPECT_EQ(bytes, (std::array<uint8_t, 6>{0xcc, 0x78, 0x56, 0x34, 0x12, 0xcc}));
  }
  storeBytes(bytes.data() + 1, -0.0f);
  EXPECT_EQ(std::bit_cast<uint32_t>(loadBytes<float>(bytes.data() + 1)), 0x80000000u);
  EXPECT_EQ(bytes.front(), 0xcc);
  EXPECT_EQ(bytes.back(), 0xcc);
}

TEST(AssetBytesTest, UniformSizeRejectsOversizeAndAvoidsIntegerWrap) {
  EXPECT_EQ(uniformBufferSize(0), 16u);
  EXPECT_EQ(uniformBufferSize(17), 32u);
  EXPECT_EQ(uniformBufferSize(65536), 65536u);
  EXPECT_THROW(static_cast<void>(uniformBufferSize(65537)), std::runtime_error);
  EXPECT_THROW(static_cast<void>(uniformBufferSize(std::numeric_limits<uint32_t>::max())),
               std::runtime_error);
}

TEST(AssetBytesTest, IntegerAndFloatUniformWritesAreCheckedBeforeMutation) {
  std::array<uint8_t, 16> bytes{};
  const std::array<int32_t, 2> integers{0x12345678, -1};
  writeUniformWords<int32_t>(bytes, 4, integers);
  EXPECT_EQ(loadBytes<int32_t>(bytes.data() + 4), integers[0]);
  EXPECT_EQ(loadBytes<int32_t>(bytes.data() + 8), integers[1]);
  const auto expected = bytes;
  EXPECT_THROW(writeUniformWords<int32_t>(bytes, 13, std::span(integers).first(1)),
               std::runtime_error);
  EXPECT_THROW(writeUniformWords<int32_t>(bytes, std::numeric_limits<size_t>::max(), integers),
               std::runtime_error);
  const std::array<float, 2> floats{0.5f, 1.0f};
  EXPECT_THROW(writeUniformWords<float>(bytes, 12, floats), std::runtime_error);
  EXPECT_EQ(bytes, expected);
  writeUniformWords<float>(bytes, 8, floats);
  EXPECT_EQ(loadBytes<float>(bytes.data() + 8), 0.5f);
  EXPECT_EQ(loadBytes<float>(bytes.data() + 12), 1.0f);
}

TEST(AssetBytesTest, FormatEncodersAndDecodersPreserveKnownValues) {
  const std::array<float, 4> input{1.0f, 0.0f, 0.5f, 1.0f};
  for (const char* name :
       {"RGBA32F", "RGBA16F", "RGBA8", "RGBA8_SRGB", "R11G11B10F", "RGB10A2", "R16F", "R32F"}) {
    SCOPED_TRACE(name);
    const auto& format = lookupFormat(name);
    std::array<uint8_t, 18> bytes{};
    bytes.front() = 0xcc;
    bytes.back() = 0xcc;
    std::array<float, 4> decoded{};
    encodeFromFloatRGBA(format, input.data(), 1, bytes.data() + 1);
    decodeToFloatRGBA(format, bytes.data() + 1, 1, decoded.data());
    EXPECT_EQ(decoded[0], 1.0f);
    EXPECT_EQ(decoded[1], 0.0f);
    EXPECT_EQ(decoded[3], 1.0f);
    EXPECT_EQ(bytes.front(), 0xcc);
    EXPECT_EQ(bytes.back(), 0xcc);
    if (format.bytesPerPixel == 2 || std::string(name) == "R32F") {
      EXPECT_EQ(decoded[2], 0.0f);
    } else {
      EXPECT_NEAR(decoded[2], 0.5f, 0.005f);
    }
  }
}

class SpirvReadTest : public testing::Test {
 protected:
  void SetUp() override {
    static std::atomic<unsigned> serial{0};
    for (unsigned attempt = 0; attempt < 100; ++attempt) {
      directory_ = std::filesystem::temp_directory_path() /
                   ("shaderopt-assets-" +
                    std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) +
                    "-" + std::to_string(serial++));
      std::error_code error;
      owned_ = std::filesystem::create_directory(directory_, error);
      ASSERT_FALSE(error) << error.message();
      if (owned_) {
        return;
      }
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
    return (directory_ / "shader.spv").string();
  }

  void writeWords(const std::vector<uint32_t>& words) {
    std::ofstream output(file(), std::ios::binary);
    output.write(reinterpret_cast<const char*>(words.data()),
                 static_cast<std::streamsize>(words.size() * sizeof(uint32_t)));
    ASSERT_TRUE(output.good());
  }

  std::filesystem::path directory_;
  bool owned_ = false;
};

std::string scenarioFixture(const std::array<std::string, 5>& names) {
  return "[scenario]\nname=" + names[0] + "\nwidth=1\nheight=1\n[[inputs]]\nname=" + names[1] +
         "\n[[passes]]\nname=" + names[2] + "\nshader=" + names[3] +
         "\n[passes.output]\nformat=\"RGBA32F\"\n[quality]\noutputs=[" + names[4] + "]\n";
}

TEST_F(SpirvReadTest, ScenarioRejectsNamesBeforeTheyCanFormOutputPaths) {
  const std::array<std::string, 5> valid{
      R"("safe")", R"("scene")", R"("render")", R"("copy")", R"("render")"};
  const auto path = (directory_ / "scenario.toml").string();
  for (size_t field = 0; field < valid.size(); ++field) {
    for (const char* invalid : {R"("")",
                                R"(".")",
                                R"("..")",
                                R"("../outside")",
                                R"("/absolute")",
                                R"("a\\b")",
                                R"("C:relative")",
                                R"("a\u0000b")"}) {
      SCOPED_TRACE(field);
      SCOPED_TRACE(invalid);
      auto names = valid;
      names[field] = invalid;
      {
        std::ofstream output(path);
        output << scenarioFixture(names);
        ASSERT_TRUE(output.good());
      }
      try {
        static_cast<void>(loadScenario(path));
        FAIL() << "unsafe scenario identifier was accepted";
      } catch (const std::runtime_error& error) {
        EXPECT_NE(std::string(error.what()).find("unsafe filesystem identifier"),
                  std::string::npos);
      }
    }
  }
}

TEST_F(SpirvReadTest, ScenarioPreservesSpaceAndUnicodeIdentifiers) {
  const std::array<std::string, 5> names{
      R"("Creative demo ✨")", R"("input photo")", R"("render ✨")", R"("copy")", R"("render ✨")"};
  const auto path = (directory_ / "scenario.toml").string();
  {
    std::ofstream output(path);
    output << scenarioFixture(names);
    ASSERT_TRUE(output.good());
  }
  const auto scenario = loadScenario(path);
  EXPECT_EQ(scenario.name, "Creative demo ✨");
  ASSERT_EQ(scenario.inputs.size(), 1u);
  ASSERT_EQ(scenario.passes.size(), 1u);
  EXPECT_EQ(scenario.inputs.front().name, "input photo");
  EXPECT_EQ(scenario.passes.front().name, "render ✨");
  EXPECT_EQ(scenario.qualityOutputs, (std::vector<std::string>{"render ✨"}));
}

TEST_F(SpirvReadTest, ReadAcceptsExactHeaderAndRejectsMalformedSizeOrMagic) {
  const std::vector<uint32_t> header{SpvMagicNumber, SpvVersion, 0, 1, 0};
  writeWords(header);
  EXPECT_EQ(readSpirv(file()), header);
  writeWords({0, SpvVersion, 0, 1, 0});
  EXPECT_THROW(readSpirv(file()), std::runtime_error);
  writeWords({SpvMagicNumber, 0, 0, 1});
  EXPECT_THROW(readSpirv(file()), std::runtime_error);
  writeWords(header);
  {
    std::ofstream extra(file(), std::ios::binary | std::ios::app);
    extra.put(0);
  }
  EXPECT_THROW(readSpirv(file()), std::runtime_error);
}

TEST_F(SpirvReadTest, ReadRejectsOversizedFileBeforeReadingItsContents) {
  writeWords({SpvMagicNumber, SpvVersion, 0, 1, 0});
  std::filesystem::resize_file(file(), 16 * 1024 * 1024 + 4);
  try {
    static_cast<void>(readSpirv(file()));
    FAIL() << "oversized SPIR-V was accepted";
  } catch (const std::runtime_error& error) {
    EXPECT_NE(std::string(error.what()).find("16 MiB limit"), std::string::npos);
  }
}

} // namespace
} // namespace shaderlab
