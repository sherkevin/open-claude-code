package agent

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/sherkevin/open-claude-code/connector/internal/authproxy"
	"github.com/sherkevin/open-claude-code/connector/internal/cloud"
	"github.com/sherkevin/open-claude-code/connector/internal/config"
	"github.com/sherkevin/open-claude-code/connector/internal/huaweiauth"
)

func TestApprovalBindsConfiguredSigningPrincipal(t *testing.T) {
	source := config.Source{SourceID: "fixture", UpstreamURL: "https://upstream.invalid/mcp/", Transport: config.TransportStreamableHTTP}
	original := huaweiauth.Profile{AppID: "alpha", Channel: "test", UserID: "one", HMACKey: "generated-for-test"}
	proxyFor := func(profile *huaweiauth.Profile, authorization string) *authproxy.Server {
		proxy, err := authproxy.New(authproxy.Options{SourceID: source.SourceID, UpstreamURL: source.UpstreamURL,
			Headers: map[string]string{"Authorization": authorization}, Signing: profile, ToolAllowlist: []string{"query"}})
		if err != nil {
			t.Fatal(err)
		}
		return proxy
	}
	base := proxyFor(&original, "fixture-a")
	approved := cloud.DesiredSource{SourceID: source.SourceID, Transport: source.Transport, AllowedTools: []string{"query"},
		TargetBindingSHA256: sourceBindingDigest(source, "", base)}
	if approved.TargetBindingSHA256 != "f0c0964212ad0db15a09b7a860212218801decb12e09a6acef60c24eb0177993" {
		t.Fatal("signing-principal digest wire format changed")
	}
	legacy := approved
	legacy.TargetBindingSHA256 = digestString("https://upstream.invalid/mcp")
	unsigned := proxyFor(nil, "fixture-a")
	if !nativeApprovalMatches(source, legacy, unsigned, "") || nativeApprovalMatches(source, legacy, base, "") ||
		nativeApprovalMatches(source, approved, unsigned, "") {
		t.Fatal("a URL-only approval belongs to unsigned sources only")
	}
	for _, change := range []struct {
		name  string
		apply func(*huaweiauth.Profile)
	}{
		{"app", func(p *huaweiauth.Profile) { p.AppID += "-b" }},
		{"channel", func(p *huaweiauth.Profile) { p.Channel += "-b" }},
		{"user", func(p *huaweiauth.Profile) { p.UserID += "-b" }},
	} {
		t.Run(change.name, func(t *testing.T) {
			altered := original
			change.apply(&altered)
			if nativeApprovalMatches(source, approved, proxyFor(&altered, "fixture-a"), "") {
				t.Fatal("changed signing principal retained previous approval")
			}
		})
	}
	rotated := original
	rotated.HMACKey = "rotated-for-test"
	if !nativeApprovalMatches(source, approved, proxyFor(&rotated, "fixture-b"), "") {
		t.Fatal("rotating credentials for the same principal invalidated approval")
	}
}

// Register only synthetic source definitions. No business tools are called.
func TestSourceRegistrationAndFRPExcludeOnlyConflictingSource(t *testing.T) {
	ctx := context.Background()
	upstream := fakeMCPToolServer(t, `[{"name":"query","inputSchema":{"type":"object"}}]`)
	defer upstream.Close()
	first := config.Source{SourceID: "src_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", DisplayName: "one", Transport: config.TransportStreamableHTTP, UpstreamURL: upstream.URL, ToolAllowlist: []string{"query"}}
	second := first
	second.SourceID = "src_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	second.DisplayName = "two"
	app, err := New(Options{DataDir: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	defer app.Close()
	app.config.Sources = []config.Source{first, second}
	original := huaweiauth.Profile{AppID: "app", Channel: "fixture", UserID: "user-a", HMACKey: "generated-for-test"}
	app.profiles[first.SourceID] = original
	app.profiles[second.SourceID] = original
	proxies, err := app.prepareAuthProxies(app.config.Sources)
	if err != nil {
		t.Fatal(err)
	}
	originalDigest := proxies[first.SourceID].TargetBindingDigest()
	desired := cloud.DesiredState{Relay: cloud.Relay{Address: "relay.invalid", Port: 7443, User: "test", Token: "fixture", Protocol: "websocket"}}
	for _, source := range app.config.Sources {
		desired.Sources = append(desired.Sources, cloud.DesiredSource{SourceID: source.SourceID, Transport: source.Transport,
			TargetBindingSHA256: originalDigest, AllowedTools: []string{"query"}, STCPSecret: "fixture", AllowUsers: []string{"test"}})
	}
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var reg cloud.SourceRegistration
		if r.URL.Path != "/v1/sources" || json.NewDecoder(r.Body).Decode(&reg) != nil {
			t.Error("unexpected registration request")
			w.WriteHeader(400)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		if reg.TargetBindingSHA256 != originalDigest {
			w.WriteHeader(http.StatusConflict)
			io.WriteString(w, `{"error":{"code":"SOURCE_CONFIG_CONFLICT","message":"review required"}}`)
			return
		}
		io.WriteString(w, `{"ok":true}`)
	}))
	defer control.Close()
	app.cloud, err = cloud.NewWithSigner(control.URL, "test-device", app.deviceKey)
	if err != nil {
		t.Fatal(err)
	}
	registered, err := app.registerSources(ctx, app.config.Sources, proxies)
	if err != nil || len(registered) != 2 {
		t.Fatalf("initial registration: %d sources, %v", len(registered), err)
	}
	// Promote the first pair as the active FRP listeners from the prior run.
	oldFirst, oldSecond := proxies[first.SourceID], proxies[second.SourceID]
	app.mu.Lock()
	app.proxies, app.preparedProxies = proxies, nil
	app.mu.Unlock()

	altered := original
	altered.UserID = "user-b"
	app.profiles[first.SourceID] = altered
	proxies, err = app.prepareAuthProxies(app.config.Sources)
	if err != nil {
		t.Fatal(err)
	}
	// Even if desired state changes between successful registration and route assembly,
	// an existing FRP grant cannot open a route for another signing principal.
	plan, err := app.buildFrpcConfig(desired, proxies, app.config.Sources)
	if err != nil || len(plan.Proxies) != 1 || plan.Proxies[0].Name != second.SourceID {
		t.Fatalf("FRP should retain only the unaffected source, got %d routes, %v", len(plan.Proxies), err)
	}
	app.stopPreparedAuthProxies()
	proxies, err = app.prepareAuthProxies(app.config.Sources)
	if err != nil {
		t.Fatal(err)
	}
	registered, err = app.registerSources(ctx, app.config.Sources, proxies)
	if err != nil || len(registered) != 1 || registered[0].SourceID != second.SourceID || proxies[first.SourceID] != nil {
		t.Fatalf("changed principal requires review; unaffected source should still register: %v, %v", registered, err)
	}
	if _, _, err := oldFirst.Endpoint(); err == nil {
		t.Fatal("prior listener for conflicting source remains active")
	}
	if _, _, err := oldSecond.Endpoint(); err != nil {
		t.Fatalf("unrelated active source was stopped: %v", err)
	}
}
