//! macOS route management through the documented `route` command.
//!
//! Only explicit, non-default destinations are managed. Before adding a route
//! the current lookup is checked and an existing specific route is never
//! overwritten: that avoids breaking a VPN or another networking service. Every
//! added route is verified by looking it up again; failures remove what was
//! already added.

use std::net::IpAddr;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::traits::{PlatformError, Result};

use super::super::commands::{CommandRunner, classify_failure, is_permission_failure};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum RouteFamily {
    #[default]
    Inet,
    Inet6,
}

impl RouteFamily {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Inet => "inet",
            Self::Inet6 => "inet6",
        }
    }

    pub fn from_ip(address: IpAddr) -> Self {
        match address {
            IpAddr::V4(_) => Self::Inet,
            IpAddr::V6(_) => Self::Inet6,
        }
    }

    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "inet" | "ipv4" | "4" => Ok(Self::Inet),
            "inet6" | "ipv6" | "6" => Ok(Self::Inet6),
            other => Err(PlatformError::Other(format!(
                "unsupported route family: {other}"
            ))),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RouteSpec {
    pub destination: String,
    #[serde(default)]
    pub gateway: Option<String>,
    #[serde(default)]
    pub interface: Option<String>,
    #[serde(default)]
    pub family: RouteFamily,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ParsedRoute {
    #[serde(default)]
    pub route_to: Option<String>,
    #[serde(default)]
    pub destination: Option<String>,
    #[serde(default)]
    pub gateway: Option<String>,
    #[serde(default)]
    pub interface: Option<String>,
    #[serde(default)]
    pub is_default: bool,
}

fn parse_destination(destination: &str) -> Result<(IpAddr, Option<u8>)> {
    let trimmed = destination.trim();
    if trimmed.is_empty() {
        return Err(PlatformError::Other(
            "route destination must not be empty".to_string(),
        ));
    }
    if trimmed.eq_ignore_ascii_case("default") {
        return Err(PlatformError::Other(
            "refusing to manage the system default route".to_string(),
        ));
    }
    if trimmed.starts_with('-') || trimmed.chars().any(char::is_whitespace) {
        return Err(PlatformError::Other(format!(
            "invalid route destination: {destination:?}"
        )));
    }
    let (address_part, prefix) = match trimmed.split_once('/') {
        Some((address, prefix)) => {
            let prefix = prefix.parse::<u8>().map_err(|_| {
                PlatformError::Other(format!("invalid route prefix in {destination:?}"))
            })?;
            (address, Some(prefix))
        }
        None => (trimmed, None),
    };
    let address = IpAddr::from_str(address_part)
        .map_err(|_| PlatformError::Other(format!("invalid route destination: {destination:?}")))?;
    if let Some(prefix) = prefix {
        let max = match address {
            IpAddr::V4(_) => 32,
            IpAddr::V6(_) => 128,
        };
        if prefix > max {
            return Err(PlatformError::Other(format!(
                "route prefix /{prefix} exceeds family maximum /{max}"
            )));
        }
        if prefix == 0 {
            return Err(PlatformError::Other(
                "refusing to manage a default route prefix (/0)".to_string(),
            ));
        }
    }
    if address.is_unspecified() {
        return Err(PlatformError::Other(
            "refusing to route the unspecified address".to_string(),
        ));
    }
    Ok((address, prefix))
}

pub fn validate_route_spec(spec: &RouteSpec) -> Result<()> {
    let (address, _prefix) = parse_destination(&spec.destination)?;
    let inferred = RouteFamily::from_ip(address);
    if inferred != spec.family {
        return Err(PlatformError::Other(format!(
            "route destination {} does not match family {}",
            spec.destination,
            spec.family.as_str()
        )));
    }
    match (&spec.gateway, &spec.interface) {
        (None, None) => Err(PlatformError::Other(format!(
            "route {} needs a gateway or an interface",
            spec.destination
        ))),
        (Some(_), Some(_)) => Err(PlatformError::Other(format!(
            "route {} must specify either a gateway or an interface, not both",
            spec.destination
        ))),
        (Some(gateway), None) => {
            let trimmed = gateway.trim();
            if trimmed.is_empty()
                || trimmed.starts_with('-')
                || trimmed.chars().any(char::is_whitespace)
            {
                return Err(PlatformError::Other(format!(
                    "invalid route gateway: {gateway:?}"
                )));
            }
            let parsed = IpAddr::from_str(trimmed).map_err(|_| {
                PlatformError::Other(format!("invalid route gateway IP: {gateway:?}"))
            })?;
            if RouteFamily::from_ip(parsed) != spec.family {
                return Err(PlatformError::Other(format!(
                    "route gateway {trimmed} does not match family {}",
                    spec.family.as_str()
                )));
            }
            Ok(())
        }
        (None, Some(interface)) => {
            let trimmed = interface.trim();
            if trimmed.is_empty()
                || trimmed.starts_with('-')
                || !trimmed
                    .chars()
                    .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | '-'))
            {
                return Err(PlatformError::Other(format!(
                    "invalid route interface: {interface:?}"
                )));
            }
            Ok(())
        }
    }
}

fn route_args(verb: &str, spec: &RouteSpec) -> Result<Vec<String>> {
    validate_route_spec(spec)?;
    let destination = spec.destination.trim();
    let mut args = vec!["-n".to_string(), verb.to_string()];
    if spec.family == RouteFamily::Inet6 {
        args.push("-inet6".to_string());
    }
    if destination.contains('/') {
        args.push("-net".to_string());
    } else {
        args.push("-host".to_string());
    }
    args.push(destination.to_string());
    if let Some(gateway) = &spec.gateway {
        args.push(gateway.trim().to_string());
    } else if let Some(interface) = &spec.interface {
        args.push("-interface".to_string());
        args.push(interface.trim().to_string());
    }
    Ok(args)
}

/// Parse `route -n get <destination>` output.
pub fn parse_route_get(output: &str) -> Option<ParsedRoute> {
    let mut route = ParsedRoute::default();
    let mut saw_route = false;
    for raw in output.lines() {
        let line = raw.trim();
        if let Some(value) = line.strip_prefix("route to:") {
            route.route_to = Some(value.trim().to_string());
            saw_route = true;
        } else if let Some(value) = line.strip_prefix("destination:") {
            route.destination = Some(value.trim().to_string());
            saw_route = true;
        } else if let Some(value) = line.strip_prefix("gateway:") {
            route.gateway = Some(value.trim().to_string());
        } else if let Some(value) = line.strip_prefix("interface:") {
            route.interface = Some(value.trim().to_string());
        }
    }
    if !saw_route {
        return None;
    }
    let destination = route.destination.as_deref().unwrap_or_default();
    route.is_default = destination == "default" || destination == "0.0.0.0" || destination == "::";
    Some(route)
}

/// Look up the route macOS would use for `destination`. A missing route returns
/// `Ok(None)`; permission errors are surfaced explicitly.
pub fn get_route(
    runner: &dyn CommandRunner,
    destination: &str,
    family: RouteFamily,
) -> Result<Option<ParsedRoute>> {
    let mut args = vec!["-n".to_string(), "get".to_string()];
    if family == RouteFamily::Inet6 {
        args.push("-inet6".to_string());
    }
    args.push(destination.trim().to_string());
    let output = runner.run("route", &args)?;
    if output.success {
        return Ok(parse_route_get(&output.stdout));
    }
    if is_permission_failure(&output) {
        return Err(classify_failure(
            &format!("route {}", args.join(" ")),
            &output,
        ));
    }
    let text = format!("{} {}", output.stdout, output.stderr).to_ascii_lowercase();
    if text.contains("not in table") || text.contains("not found") {
        return Ok(None);
    }
    Err(classify_failure(
        &format!("route {}", args.join(" ")),
        &output,
    ))
}

fn delete_route(runner: &dyn CommandRunner, spec: &RouteSpec) -> Result<()> {
    let args = route_args("delete", spec)?;
    let output = runner.run("route", &args)?;
    if output.success {
        return Ok(());
    }
    let text = format!("{} {}", output.stdout, output.stderr).to_ascii_lowercase();
    if text.contains("not in table") || text.contains("not found") {
        return Ok(());
    }
    Err(classify_failure(
        &format!("route {}", args.join(" ")),
        &output,
    ))
}

/// Add explicit routes transactionally. Existing specific routes are never
/// overwritten; each added route is verified and rolled back on failure.
pub fn apply(runner: &dyn CommandRunner, routes: &[RouteSpec]) -> Result<()> {
    if routes.is_empty() {
        return Ok(());
    }
    for (index, spec) in routes.iter().enumerate() {
        validate_route_spec(spec)?;
        for earlier in &routes[..index] {
            if earlier.family == spec.family
                && earlier.destination.trim() == spec.destination.trim()
            {
                return Err(PlatformError::Other(format!(
                    "duplicate route destination: {}",
                    spec.destination
                )));
            }
        }
    }
    for spec in routes {
        if let Some(existing) = get_route(runner, spec.destination.trim(), spec.family)? {
            if !existing.is_default {
                return Err(PlatformError::Other(format!(
                    "refusing to overwrite existing route to {} (gateway {:?}, interface {:?})",
                    spec.destination, existing.gateway, existing.interface
                )));
            }
        }
    }

    let mut added: Vec<&RouteSpec> = Vec::new();
    let apply_result = (|| -> Result<()> {
        for spec in routes {
            let args = route_args("add", spec)?;
            let output = runner.run("route", &args)?;
            if !output.success {
                return Err(classify_failure(
                    &format!("route {}", args.join(" ")),
                    &output,
                ));
            }
            added.push(spec);
        }
        for spec in routes {
            let Some(parsed) = get_route(runner, spec.destination.trim(), spec.family)? else {
                return Err(PlatformError::Other(format!(
                    "route verification failed for {}: route not found after add",
                    spec.destination
                )));
            };
            if parsed.is_default {
                return Err(PlatformError::Other(format!(
                    "route verification failed for {}: got the default route",
                    spec.destination
                )));
            }
            if let Some(gateway) = &spec.gateway {
                if parsed.gateway.as_deref() != Some(gateway.trim()) {
                    return Err(PlatformError::Other(format!(
                        "route verification failed for {}: expected gateway {}, got {:?}",
                        spec.destination,
                        gateway.trim(),
                        parsed.gateway
                    )));
                }
            }
            if let Some(interface) = &spec.interface {
                if parsed.interface.as_deref() != Some(interface.trim()) {
                    return Err(PlatformError::Other(format!(
                        "route verification failed for {}: expected interface {}, got {:?}",
                        spec.destination,
                        interface.trim(),
                        parsed.interface
                    )));
                }
            }
        }
        Ok(())
    })();

    if let Err(error) = apply_result {
        let mut rollback_errors = Vec::new();
        for spec in added.into_iter().rev() {
            if let Err(rollback_error) = delete_route(runner, spec) {
                rollback_errors.push(rollback_error.to_string());
            }
        }
        if rollback_errors.is_empty() {
            return Err(error);
        }
        return Err(PlatformError::Other(format!(
            "{error}; route rollback failed: {}",
            rollback_errors.join("; ")
        )));
    }
    Ok(())
}

/// Remove routes previously added by [`apply`] and verify they are gone.
/// A route that is already absent is treated as removed (idempotent cleanup).
pub fn remove(runner: &dyn CommandRunner, routes: &[RouteSpec]) -> Result<()> {
    let mut errors: Vec<PlatformError> = Vec::new();
    for spec in routes.iter().rev() {
        if let Err(error) = validate_route_spec(spec) {
            errors.push(PlatformError::Other(format!(
                "{}: {error}",
                spec.destination
            )));
            continue;
        }
        if let Err(error) = delete_route(runner, spec) {
            match error {
                PlatformError::PermissionDenied { operation, detail } => {
                    errors.push(PlatformError::PermissionDenied {
                        operation: format!("{operation} ({})", spec.destination),
                        detail,
                    })
                }
                other => errors.push(PlatformError::Other(format!(
                    "{}: {other}",
                    spec.destination
                ))),
            }
            continue;
        }
        match get_route(runner, spec.destination.trim(), spec.family) {
            Ok(Some(parsed)) if !parsed.is_default => errors.push(PlatformError::Other(format!(
                "route still present after delete: {}",
                spec.destination
            ))),
            Ok(_) => {}
            Err(error) => errors.push(error),
        }
    }
    if errors.is_empty() {
        return Ok(());
    }
    if errors.len() == 1 {
        return Err(errors.remove(0));
    }
    if errors
        .iter()
        .all(|error| matches!(error, PlatformError::PermissionDenied { .. }))
    {
        let detail = errors
            .iter()
            .map(|error| error.to_string())
            .collect::<Vec<_>>()
            .join("; ");
        return Err(PlatformError::PermissionDenied {
            operation: "macOS route cleanup".to_string(),
            detail,
        });
    }
    let detail = errors
        .iter()
        .map(|error| error.to_string())
        .collect::<Vec<_>>()
        .join("; ");
    Err(PlatformError::Other(format!(
        "macOS route cleanup failed: {detail}"
    )))
}

/// Current default route for status/diagnostics.
pub fn default_route(
    runner: &dyn CommandRunner,
    family: RouteFamily,
) -> Result<Option<ParsedRoute>> {
    get_route(runner, "default", family)
}
