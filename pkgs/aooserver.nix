{
  lib,
  stdenv,
  fetchFromGitHub,
  pkg-config,
  curl,
}:

stdenv.mkDerivation (finalAttrs: {
  pname = "aooserver";
  version = "unstable-2023-11-28";

  src = fetchFromGitHub {
    owner = "essej";
    repo = "aooserver";
    rev = "81a4cf94cfc0b25a7efa8fdbb4d53a0ecf00f10b";
    hash = "sha256-d7AUF/65l9L7caqX9nxCvaMQVqCbONU5RYN+5glkKn0=";
  };

  patches = [ ./aooserver-aliases.patch ];

  nativeBuildInputs = [ pkg-config ];
  buildInputs = [
    curl
    curl.dev
  ];

  buildPhase = ''
    runHook preBuild
    cd Builds/LinuxMakefile
    make CONFIG=Release -j"''${NIX_BUILD_CORES:-1}"
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    install -Dm755 build/aooserver "$out/bin/aooserver"
    runHook postInstall
  '';

  meta = {
    description = "Standalone AOO connection server used by SonoBus";
    homepage = "https://github.com/essej/aooserver";
    license = lib.licenses.gpl3Plus;
    platforms = lib.platforms.linux;
    mainProgram = "aooserver";
  };
})
