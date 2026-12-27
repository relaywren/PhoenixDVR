using System;
using System.IO;

namespace PhoenixSetup {
 public static class LearningRelease {
  public const string Version="2026.12.27-build56";
  public const string PayloadSha="4def224738dc33089bec41934b380a24607b9ce0c1158b4cb22a90a46c9c0603";
  public const string CleanBootSha="6bff70a873b2b40a31b545adf617f9d63403c25e4db5edde0a0cb5dd60014369";
  public static void RequireReviewedPayload(string payload){
   if(Json.Sha(Path.Combine(payload,"payload.json"))!=PayloadSha)throw new IOException("This installer requires its matching USB payload. Extract the complete installer ZIP.");
   var manifest=Usb.Validate(payload);if(manifest.ProtocolVersion!=7)throw new IOException("The supported installer protocol is required.");
   if(Json.Sha(Path.Combine(payload,"phoenix","clean-boot-package.tar.gz"))!=CleanBootSha)throw new IOException("The DVR package is not the reviewed companion package.");
  }
 }
}
