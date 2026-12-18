# Shared AVR features

Approved in chat: group receiver actions through an abstract feature-based AVR
interface; add Mute and proceed.

## Design

Expose Set input, Turn on, Turn off and Mute once in the automation picker.
Each action selects a configured receiver across brands; Set input offers only
that receiver's inputs. Features are declared by each AVR implementation.
Mute explicitly enables mute (idempotent), while routed keyboard mute retains
its existing toggle semantics. No new transport protocols or dependencies.

Use a shared abstract base for the five AVR plugins' slot contracts and isolated,
short-lived action instances. A manager-owned grouped action adapter delegates
to the exact plugin/profile pair. Existing brand-specific saved slots still run;
the editor presents them as grouped slots, without an eager settings migration.
Missing profiles, unsupported features and invalid inputs fail before I/O.
Connections close on success and failure; no shared receiver configuration is
temporarily replaced. Keep all I/O on the existing signal worker.

## Approaches

Chosen: shared base plus grouped adapter, which removes picker duplication and
gives future receiver implementations one capability contract.
Rejected: helper-only refactor (leaves duplicate actions), or one monolithic
receiver plugin (unnecessarily mixes protocols and changes persisted identities).

## Validation and constraints

Python 3.10, standard-library unittest, mocked socket/HTTP boundaries only.
Preserve profile IDs, plugin IDs, route volume/mute semantics and settings schema.
Do not launch the application or contact live receivers. GUI/hardware validation
requires a separate authorized manual pass.
