{
  description = "camt2hledger — CAMT.053 XML naar hledger journal";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};

        camt2hledger = pkgs.python3Packages.buildPythonApplication {
          pname = "camt2hledger";
          version = "0.1.0";
          src = ./.;
          pyproject = true;

          build-system = [ pkgs.python3Packages.setuptools ];
          dependencies = [ pkgs.python3Packages.flask ];

          doCheck = false;
        };
      in
      {
        packages.default = camt2hledger;

        apps.default = {
          type = "app";
          program = "${camt2hledger}/bin/camt2hledger";
        };

        devShells.default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [ ps.flask ]))
          ];
        };
      }
    ) // {
      homeManagerModules.default = { config, lib, pkgs, ... }:
        let
          cfg = config.programs.camt2hledger;
        in
        {
          options.programs.camt2hledger = {
            enable = lib.mkEnableOption "camt2hledger";
          };

          config = lib.mkIf cfg.enable {
            home.packages = [ self.packages.${pkgs.system}.default ];
          };
        };
    };
}
