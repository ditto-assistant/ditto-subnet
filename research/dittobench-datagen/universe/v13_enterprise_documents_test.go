package universe

import (
	"reflect"
	"strings"
	"testing"
)

func TestV13EnterpriseNarrativeFrames(t *testing.T) {
	w, _ := GenerateV13Enterprise(99, 12, 12)
	for _, format := range []string{"slack", "email", "transcript"} {
		docs, err := RenderV13EnterpriseDocuments(w, 91, format, 128)
		if err != nil {
			t.Fatal(err)
		}
		again, err := RenderV13EnterpriseDocuments(w, 91, format, 128)
		if err != nil || !reflect.DeepEqual(docs, again) {
			t.Fatal("not reproducible")
		}
		var joined strings.Builder
		for _, doc := range docs {
			joined.WriteString(doc.Body)
		}
		if len(docs[0].Body) < 10000 {
			t.Fatal("long-record coverage missing")
		}
		for _, e := range w.Events {
			found := false
			for v := 0; v < 3; v++ {
				found = found || strings.Contains(joined.String(), enterpriseSentence(e, v))
			}
			if !found {
				t.Fatal("lost fact")
			}
		}
	}
	if _, err := RenderV13EnterpriseDocuments(w, 1, "docx", 8); err == nil {
		t.Fatal("unsupported format accepted")
	}
	if _, err := RenderV13EnterpriseDocuments(w, 1, "email", 0); err == nil {
		t.Fatal("invalid record bound accepted")
	}
}
