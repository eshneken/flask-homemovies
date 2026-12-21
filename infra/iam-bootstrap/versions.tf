terraform {
  required_version = ">= 1.15.5, < 2.0.0"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 10.0"
    }
  }
  backend "oci" {}
}
