mock_provider "oci" {
  mock_data "oci_core_image" {
    defaults = { id = "synthetic-data-id", display_name = "Oracle-Linux-9.8-aarch64-2026.09.18-0", operating_system = "Oracle Linux", operating_system_version = "9" }
  }
}
override_resource {
  target          = oci_bastion_bastion.maintenance
  values          = { private_endpoint_ip_address = "192.0.2.10" }
  override_during = plan
}
override_resource {
  target          = oci_vault_secret.runtime
  values          = { id = "test-secret" }
  override_during = plan
}
variables {
  security_source_revision = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  deployment_group_ocid    = "test-deploy-group"
  tenancy_ocid             = "test-tenancy"
  compartment_ocid         = "test-compartment"
  compartment_name         = "test-compartment-name"
  region                   = "us-ashburn-1"
  availability_domain      = "test-ad"
  image_ocid               = "test-image"
  vault_ocid               = "test-vault"
  vault_key_ocid           = "test-key"
  hostname                 = "movies.example.com"
  acme_email               = "admin@example.com"
  bastion_client_cidrs     = ["192.0.2.1/32", "198.51.100.0/23", "203.0.112.0/20"]
  image_repository         = "ghcr.io/example/home-movies"
}
override_data {
  target = data.oci_identity_compartment.application
  values = { name = "test-compartment-name" }
}
run "free_budget_and_private_host" {
  command = plan
  assert {
    condition     = oci_core_instance.web.source_details[0].source_id == var.image_ocid
    error_message = "Use the actual reviewed image OCID, not a data source's synthetic Terraform ID."
  }
  assert {
    condition     = contains(oci_identity_policy.runtime.statements, "Allow group id test-deploy-group to read instance-agent-command-execution-family in compartment id test-compartment")
    error_message = "Deployment may read execution results only in its application compartment."
  }
  assert {
    condition = (oci_core_instance.web.shape == "VM.Standard.A1.Flex" &&
      oci_core_instance.web.shape_config[0].ocpus == 1 &&
      oci_core_instance.web.shape_config[0].memory_in_gbs == 2 &&
    oci_core_instance.web.source_details[0].boot_volume_size_in_gbs == "50")
    error_message = "Keep the A1 host within the reviewed CPU/RAM/disk budget."
  }
  assert {
    condition     = oci_core_instance.web.instance_options[0].are_legacy_imds_endpoints_disabled
    error_message = "IMDSv1 must always be disabled."
  }
  assert {
    condition     = !oci_core_instance.web.create_vnic_details[0].assign_public_ip && oci_core_subnet.application.prohibit_public_ip_on_vnic
    error_message = "The application VM must have no public IP and its subnet must prohibit them."
  }
  assert {
    condition     = !oci_core_subnet.load_balancer.prohibit_public_ip_on_vnic
    error_message = "The NLB must have a separate public subnet."
  }
  assert {
    condition     = !oci_network_load_balancer_network_load_balancer.web.is_preserve_source_destination
    error_message = "Use full NAT so the VM can restrict inbound traffic to the NLB."
  }
  assert {
    condition     = toset(keys(oci_core_network_security_group_security_rule.public_web)) == toset(["80", "443"])
    error_message = "Expose only HTTP/HTTPS through the NLB."
  }
  assert {
    condition     = toset(keys(oci_core_network_security_group_security_rule.web_from_nlb)) == toset(["80", "443", "8080"])
    error_message = "Only NLB web and health traffic may enter the VM."
  }
  assert {
    condition     = strcontains(local.cloud_init, "127.0.0.1:5000:5000")
    error_message = "The application container must bind only to loopback."
  }
  assert {
    condition     = oci_vault_secret.runtime.secret_content[0].content == base64encode("{}")
    error_message = "Terraform may initialize only an empty placeholder, never runtime credentials."
  }
}

run "restricted_maintenance" {
  command = plan
  assert {
    condition     = oci_bastion_bastion.maintenance.max_session_ttl_in_seconds == 3600 && toset(oci_bastion_bastion.maintenance.client_cidr_block_allow_list) == toset(var.bastion_client_cidrs)
    error_message = "Maintenance access must use exactly the configured CIDRs and one-hour sessions."
  }
  assert {
    condition     = contains([for p in oci_core_instance.web.agent_config[0].plugins_config : p.name if p.desired_state == "ENABLED"], "Bastion")
    error_message = "Enable the managed SSH Bastion plugin."
  }
  assert {
    condition     = oci_core_network_security_group_security_rule.ssh_from_bastion.tcp_options[0].destination_port_range[0].min == 22 && oci_core_network_security_group_security_rule.ssh_from_bastion.tcp_options[0].destination_port_range[0].max == 22
    error_message = "The maintenance ingress rule must expose only SSH."
  }
  assert {
    condition     = oci_core_network_security_group_security_rule.ssh_from_bastion.source == "${oci_bastion_bastion.maintenance.private_endpoint_ip_address}/32"
    error_message = "SSH must enter only from the managed Bastion endpoint, never directly from public client CIDRs."
  }
  assert {
    condition = (length(oci_core_security_list.application.ingress_security_rules) == 0 &&
      one(oci_core_security_list.application.egress_security_rules).destination == var.subnet_cidr &&
      one(oci_core_security_list.application.egress_security_rules).protocol == "6" &&
      one(oci_core_security_list.application.egress_security_rules).tcp_options[0].min == 22 &&
    one(oci_core_security_list.application.egress_security_rules).tcp_options[0].max == 22)
    error_message = "Bastion needs outbound private-subnet SSH; do not add subnet-wide ingress."
  }
}
run "reject_broad_maintenance_allowlist" {
  command = plan
  variables {
    bastion_client_cidrs = ["192.0.2.1/32", "0.0.0.0/0"]
  }
  expect_failures = [var.bastion_client_cidrs]
}
run "reject_empty_maintenance_allowlist" {
  command = plan
  variables {
    bastion_client_cidrs = []
  }
  expect_failures = [var.bastion_client_cidrs]
}
run "reject_invalid_maintenance_cidr" {
  command = plan
  variables {
    bastion_client_cidrs = ["not-a-cidr"]
  }
  expect_failures = [var.bastion_client_cidrs]
}
run "reject_ipv6_maintenance_cidr" {
  command = plan
  variables {
    bastion_client_cidrs = ["2001:db8::/32"]
  }
  expect_failures = [var.bastion_client_cidrs]
}
run "reject_noncanonical_maintenance_cidr" {
  command = plan
  variables {
    bastion_client_cidrs = ["192.0.2.1/24"]
  }
  expect_failures = [var.bastion_client_cidrs]
}
run "reject_wrong_compartment" {
  command = plan
  variables {
    compartment_name = "different-compartment"
  }
  expect_failures = [oci_core_vcn.application]
}
run "reviewed_security_bootstrap" {
  command = plan
  assert {
    condition     = length(oci_core_instance.web.metadata.user_data) < 31000 && startswith(oci_core_instance.web.metadata.user_data, "H4sI")
    error_message = "Gzipped cloud-init must fit OCI metadata limits, including room for other keys."
  }
  assert {
    condition     = strcontains(local.cloud_init, "install_security_tools.sh") && strcontains(local.cloud_init, "caddy-source.json") && !strcontains(local.cloud_init, "dnf-automatic")
    error_message = "New VMs require the reviewed Caddy/status installer; OSMH is the sole OS updater."
  }
  assert {
    condition     = !oci_core_instance.web.create_vnic_details[0].assign_public_ip && oci_core_instance.web.instance_options[0].are_legacy_imds_endpoints_disabled
    error_message = "Security bootstrapping must preserve private access and IMDSv2."
  }
}

run "unreviewed_platform_image_rejected" {
  command = plan
  override_data {
    target = data.oci_core_image.reviewed
    values = { display_name = "unreviewed-image", operating_system = "Oracle Linux", operating_system_version = "9" }
  }
  expect_failures = [oci_core_instance.web]
}
