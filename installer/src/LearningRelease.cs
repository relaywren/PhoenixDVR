using System;
using System.IO;

namespace PhoenixSetup {
 public static class LearningRelease {
  public const string Version="2026.12.19-build50";
  public const string PayloadSha="e9642fbd0e28728cca36445e21ec56ab99c36f89bddef26eb198a34da091d98f";
  public const string CleanBootSha="bba08216189fe0e3e6428a747690b2c8d8ca149942599cb53399609b071af6f6";
  public static void RequireReviewedPayload(string payload){
   if(Json.Sha(Path.Combine(payload,"payload.json"))!=PayloadSha)throw new IOException("This installer requires its matching USB payload. Extract the complete installer ZIP.");
   var manifest=Usb.Validate(payload);if(manifest.ProtocolVersion!=7)throw new IOException("The supported installer protocol is required.");
   if(Json.Sha(Path.Combine(payload,"phoenix","clean-boot-package.tar.gz"))!=CleanBootSha)throw new IOException("The DVR package is not the reviewed companion package.");
  }
 }
}
