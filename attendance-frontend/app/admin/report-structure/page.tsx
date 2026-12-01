"use client";

import { useCallback, useEffect, useState } from "react";
import toast from "react-hot-toast";
import api, { getErrorMessage } from "@/lib/api";
import { getSession, isSuperAdmin } from "@/lib/auth";
import { hasPermission, usePermissions } from "@/lib/permissions";
import AppShell from "@/components/AppShell";
import Loading from "@/components/Common/Loading";

interface Department {
  id: number;
  name: string;
  is_active: boolean;
}

interface ReportType {
  id: number;
  name: string;
  department_id: number;
  sort_order: number;
  is_active: boolean;
}

interface ReportSubtype {
  id: number;
  name: string;
  type_id: number;
  has_quantity: boolean;
  has_duration: boolean;
  has_description: boolean;
  sort_order: number;
  is_active: boolean;
}

interface DefaultRow {
  id: number;
  department_id: number;
  subtype_id: number;
  is_default: boolean;
}

const isActive = (value: boolean | number) => value === true || Number(value) === 1;

export default function ReportStructurePage() {
  const { permissions } = usePermissions();
  const session = getSession();
  const canManage = isSuperAdmin(session?.role)
    || hasPermission(permissions, "report_structure.manage");
  const [loading, setLoading] = useState(true);
  const [departments, setDepartments] = useState<Department[]>([]);
  const [allTypes, setAllTypes] = useState<ReportType[]>([]);
  const [allSubtypes, setAllSubtypes] = useState<ReportSubtype[]>([]);
  const [selectedDept, setSelectedDept] = useState<number | null>(null);
  const [selectedDefaults, setSelectedDefaults] = useState<number[]>([]);
  const [showAddType, setShowAddType] = useState(false);
  const [showAddSubtype, setShowAddSubtype] = useState(false);
  const [editingTypeId, setEditingTypeId] = useState<number | null>(null);
  const [editingSubtypeId, setEditingSubtypeId] = useState<number | null>(null);
  const [newTypeName, setNewTypeName] = useState("");
  const [newSubtypeName, setNewSubtypeName] = useState("");
  const [newSubtypeTypeId, setNewSubtypeTypeId] = useState<number | null>(null);
  const [newSubtypeHasQuantity, setNewSubtypeHasQuantity] = useState(true);
  const [newSubtypeHasDuration, setNewSubtypeHasDuration] = useState(true);
  const [newSubtypeHasDescription, setNewSubtypeHasDescription] = useState(false);

  const fetchData = useCallback(async () => {
    const typesPath = canManage ? "/reports/admin/types" : "/reports/types";
    const subtypesPath = canManage ? "/reports/admin/subtypes" : "/reports/subtypes";
    const [deptRes, typeRes, subtypeRes] = await Promise.all([
      api.get<Department[]>("/reports/departments"),
      api.get<ReportType[]>(typesPath),
      api.get<ReportSubtype[]>(subtypesPath),
    ]);

    return {
      departments: deptRes.data,
      types: typeRes.data,
      subtypes: subtypeRes.data,
    };
  }, [canManage]);

  const applyFetchedData = useCallback((data: Awaited<ReturnType<typeof fetchData>>) => {
    setDepartments(data.departments);
    setAllTypes(data.types);
    setAllSubtypes(data.subtypes);
  }, []);

  const refreshData = useCallback(async () => {
    try {
      setLoading(true);
      applyFetchedData(await fetchData());
    } catch (error) {
      toast.error(getErrorMessage(error));
    } finally {
      setLoading(false);
    }
  }, [applyFetchedData, fetchData]);

  useEffect(() => {
    let active = true;
    fetchData()
      .then((data) => {
        if (active) {
          applyFetchedData(data);
          setLoading(false);
        }
      })
      .catch((error: unknown) => {
        if (active) {
          toast.error(getErrorMessage(error));
          setLoading(false);
        }
      });

    return () => {
      active = false;
    };
  }, [applyFetchedData, fetchData]);

  const getSubtypesForDepartment = (deptId: number) => {
    const types = allTypes.filter(t => t.department_id === deptId && t.is_active);
    const typeIds = types.map(t => t.id);
    return allSubtypes.filter(s => typeIds.includes(s.type_id) && s.is_active);
  };

  const handleDeleteType = async (typeId: number) => {
    const typeName = allTypes.find((type) => type.id === typeId)?.name || "this type";
    if (!confirm(`Delete report type ${typeName}? It will no longer be available for future use, but historical reports remain unchanged.`)) {
      return;
    }

    try {
      await api.delete(`/reports/admin/types/${typeId}`);
      toast.success("Report type deleted");
      await refreshData();
      if (selectedDept) {
        await handleDepartmentChange(selectedDept);
      }
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const handleDeleteSubtype = async (subtypeId: number) => {
    const subtypeName = allSubtypes.find((subtype) => subtype.id === subtypeId)?.name || "this subtype";
    if (!confirm(`Delete report subtype ${subtypeName}? It will no longer be available for future use, but historical reports remain unchanged.`)) {
      return;
    }

    try {
      await api.delete(`/reports/admin/subtypes/${subtypeId}`);
      toast.success("Report subtype deleted");
      await refreshData();
      if (selectedDept) {
        await handleDepartmentChange(selectedDept);
      }
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const handleDepartmentChange = async (deptId: number) => {
    setSelectedDept(deptId);
    try {
      const defaultRes = await api.get("/reports/default-rows", {
        params: { department_id: deptId }
      });
      const existingDefaults = defaultRes.data
        // MySQL may serialize the TINYINT flag as 1 instead of true.
        // Normalize both representations so saved defaults are visibly checked.
        .filter((r: DefaultRow) => r.is_default === true || Number(r.is_default) === 1)
        .map((r: DefaultRow) => r.subtype_id);
      setSelectedDefaults(existingDefaults);
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const handleSaveType = async () => {
    if ((!editingTypeId && !selectedDept) || !newTypeName.trim()) {
      toast.error("Please select a department and enter a type name");
      return;
    }

    try {
      if (editingTypeId !== null) {
        await api.put(`/reports/admin/types/${editingTypeId}`, {
          name: newTypeName.trim(),
        });
        toast.success("Type updated successfully");
      } else {
        await api.post("/reports/admin/types", {
          department_id: selectedDept,
          name: newTypeName.trim(),
          sort_order: 0,
          is_active: true,
        });
        toast.success("Type added successfully");
      }
      setNewTypeName("");
      setEditingTypeId(null);
      setShowAddType(false);
      await refreshData();
      if (selectedDept !== null) {
        await handleDepartmentChange(selectedDept);
      }
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const handleSaveSubtype = async () => {
    if ((!editingSubtypeId && !newSubtypeTypeId) || !newSubtypeName.trim()) {
      toast.error("Please select a type and enter a subtype name");
      return;
    }

    try {
      const payload = {
        name: newSubtypeName.trim(),
        has_quantity: newSubtypeHasQuantity,
        has_duration: newSubtypeHasDuration,
        has_description: newSubtypeHasDescription,
      };
      if (editingSubtypeId !== null) {
        await api.put(`/reports/admin/subtypes/${editingSubtypeId}`, payload);
        toast.success("Subtype updated successfully");
      } else {
        await api.post("/reports/admin/subtypes", {
          ...payload,
          type_id: newSubtypeTypeId,
          sort_order: 0,
          is_active: true,
        });
        toast.success("Subtype added successfully");
      }
      setNewSubtypeName("");
      setNewSubtypeTypeId(null);
      setNewSubtypeHasQuantity(true);
      setNewSubtypeHasDuration(true);
      setNewSubtypeHasDescription(false);
      setEditingSubtypeId(null);
      setShowAddSubtype(false);
      await refreshData();
      if (selectedDept !== null) {
        await handleDepartmentChange(selectedDept);
      }
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const editType = (type: ReportType) => {
    setEditingTypeId(type.id);
    setNewTypeName(type.name);
    setShowAddType(true);
  };

  const editSubtype = (subtype: ReportSubtype) => {
    setEditingSubtypeId(subtype.id);
    setNewSubtypeTypeId(subtype.type_id);
    setNewSubtypeName(subtype.name);
    setNewSubtypeHasQuantity(isActive(subtype.has_quantity));
    setNewSubtypeHasDuration(isActive(subtype.has_duration));
    setNewSubtypeHasDescription(isActive(subtype.has_description));
    setShowAddSubtype(true);
  };

  const enableType = async (typeId: number) => {
    try {
      await api.put(`/reports/admin/types/${typeId}/enable`);
      toast.success("Type enabled");
      await refreshData();
      if (selectedDept !== null) await handleDepartmentChange(selectedDept);
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const enableSubtype = async (subtypeId: number) => {
    try {
      await api.put(`/reports/admin/subtypes/${subtypeId}/enable`);
      toast.success("Subtype enabled");
      await refreshData();
      if (selectedDept !== null) await handleDepartmentChange(selectedDept);
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  const toggleDefault = (subtypeId: number) => {
    setSelectedDefaults(prev =>
      prev.includes(subtypeId)
        ? prev.filter(id => id !== subtypeId)
        : [...prev, subtypeId]
    );
  };

  const saveDefaults = async () => {
    if (!selectedDept) {
      toast.error("Please select a department");
      return;
    }

    try {
      await api.post("/reports/admin/default-rows", {
        department_id: selectedDept,
        subtype_ids: selectedDefaults,
      });
      toast.success("Default rows saved successfully!");
    } catch (error) {
      toast.error(getErrorMessage(error));
    }
  };

  if (loading) return <Loading fullScreen />;

  const subtypes = selectedDept ? getSubtypesForDepartment(selectedDept) : [];
  const selectedDeptName = departments.find(d => d.id === selectedDept)?.name || "";

  return (
    <AppShell requiredPermission="report_structure.view">
      <div className="space-y-6">
        <div>
          <h1 className="text-xl font-semibold text-ink-900">Report Structure</h1>
          <p className="text-sm text-ink-500">
            Manage report structure defaults for each department without affecting historical report data.
          </p>
        </div>

        <div className="rounded-xl border border-ink-200 bg-white p-4 sm:p-6 shadow-card">
          <div className="mb-4">
            <label className="block text-sm font-medium text-ink-700">Select Department</label>
            <select
              value={selectedDept || ""}
              onChange={(e) => handleDepartmentChange(Number(e.target.value))}
              className="mt-1 w-full max-w-xs rounded-lg border border-ink-200 px-3 py-2 text-sm"
            >
              <option value="">Select Department</option>
              {departments.map((dept) => (
                <option key={dept.id} value={dept.id}>
                  {dept.name}
                </option>
              ))}
            </select>
          </div>

          {selectedDept && (
            <>
              <section className="rounded-xl border border-ink-200 bg-white p-5 shadow-card">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
                <div>
                  <h3 className="text-sm font-medium text-ink-700">
                    Default Rows for {selectedDeptName}
                  </h3>
                  <p className="text-xs text-ink-400">
                    Check the rows that should appear automatically for users in this department.
                  </p>
                </div>
                <div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto sm:flex-wrap">
                  <button
                    onClick={() => {
                      setEditingTypeId(null);
                      setNewTypeName("");
                      setShowAddType(true);
                    }}
                    className="rounded-lg border border-ink-200 bg-white px-3 py-2 text-sm font-medium text-ink-600 hover:bg-ink-50"
                  >
                    + Add Type
                  </button>
                  <button
                    onClick={() => {
                      setEditingSubtypeId(null);
                      setNewSubtypeName("");
                      setNewSubtypeTypeId(null);
                      setNewSubtypeHasQuantity(true);
                      setNewSubtypeHasDuration(true);
                      setNewSubtypeHasDescription(false);
                      setShowAddSubtype(true);
                    }}
                    className="rounded-lg border border-ink-200 bg-white px-3 py-2 text-sm font-medium text-ink-600 hover:bg-ink-50"
                    disabled={allTypes.filter((t) => t.department_id === selectedDept).length === 0}
                  >
                    + Add Subtype
                  </button>
                </div>
              </div>

              {subtypes.length === 0 ? (
                <p className="text-sm text-ink-500">No subtypes available for this department.</p>
              ) : (
                <div className="space-y-3">
                  {subtypes.map((subtype) => {
                    const type = allTypes.find(t => t.id === subtype.type_id);
                    const isChecked = selectedDefaults.includes(subtype.id);
                    return (
                      <label
                        key={subtype.id}
                        className={`flex items-center gap-2 rounded-lg border p-3 cursor-pointer transition-colors ${
                          isChecked
                            ? "border-brand-400 bg-brand-50"
                            : "border-ink-200 hover:bg-ink-50"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={isChecked}
                          onChange={() => toggleDefault(subtype.id)}
                          className="rounded border-ink-300 text-brand-600 focus:ring-brand-500"
                        />
                        <span className="text-sm text-ink-700">
                          {type?.name} → {subtype.name}
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
              <div className="mt-6 flex justify-end">
                <button onClick={saveDefaults} className="min-h-11 rounded-lg bg-brand-500 px-6 py-2.5 text-sm font-semibold text-white hover:bg-brand-600">
                  Save Defaults
                </button>
              </div>
              </section>

              <section className="mt-6 rounded-xl border border-ink-200 bg-white p-5 shadow-card">
                <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
                  <div>
                    <h3 className="text-base font-semibold text-ink-900">Report Types and Subtypes</h3>
                    <p className="mt-1 text-sm text-ink-600">Deleted entries are disabled for future use. Historical report values remain unchanged.</p>
                  </div>
                </div>

                <div className="space-y-4">
                  {allTypes.filter((type) => type.department_id === selectedDept).map((type) => (
                    <div key={type.id} className="rounded-lg border border-ink-200 p-3 sm:p-4">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                          <p className="font-medium text-ink-900">{type.name}</p>
                          <p className="text-xs text-ink-500">
                            Report type{isActive(type.is_active) ? "" : " · Disabled"}
                          </p>
                        </div>
                        <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row">
                          {canManage && (
                            <button
                              onClick={() => editType(type)}
                              className="min-h-11 rounded-lg border border-ink-200 bg-white px-3 py-2 text-sm font-medium text-ink-700 hover:bg-ink-50"
                            >
                              Edit Type
                            </button>
                          )}
                          {canManage && !isActive(type.is_active) && (
                            <button
                              onClick={() => enableType(type.id)}
                              className="min-h-11 rounded-lg border border-emerald-200 bg-white px-3 py-2 text-sm font-medium text-emerald-700 hover:bg-emerald-50"
                            >
                              Enable Type
                            </button>
                          )}
                          <button
                            onClick={() => handleDeleteType(type.id)}
                            className="min-h-11 rounded-lg border border-red-200 bg-white px-3 py-2 text-sm font-medium text-red-600 hover:bg-red-50"
                          >
                            Delete Type
                          </button>
                        </div>
                      </div>
                      <div className="mt-3 space-y-2">
                        {allSubtypes.filter((subtype) => subtype.type_id === type.id).map((subtype) => (
                          <div key={subtype.id} className="flex flex-col gap-2 rounded-lg border border-ink-200 bg-ink-50 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                            <span className="text-sm text-ink-700">
                              {subtype.name}
                              {!isActive(subtype.is_active) && <span className="ml-2 text-xs text-ink-500">(Disabled)</span>}
                            </span>
                            <div className="flex flex-col gap-2 sm:flex-row">
                              {canManage && (
                                <button
                                  onClick={() => editSubtype(subtype)}
                                  className="min-h-10 rounded-lg border border-ink-200 bg-white px-2.5 py-1.5 text-xs font-medium text-ink-700 hover:bg-white"
                                >
                                  Edit Subtype
                                </button>
                              )}
                              {canManage && !isActive(subtype.is_active) && (
                                <button
                                  onClick={() => enableSubtype(subtype.id)}
                                  disabled={!isActive(type.is_active)}
                                  className="min-h-10 rounded-lg border border-emerald-200 bg-white px-2.5 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50 disabled:opacity-50"
                                >
                                  Enable Subtype
                                </button>
                              )}
                              <button
                                onClick={() => handleDeleteSubtype(subtype.id)}
                                className="min-h-10 rounded-lg border border-red-200 bg-white px-2.5 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50"
                              >
                                Delete Subtype
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            </>
          )}
        </div>
      </div>

      {showAddType && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 px-4">
          <div className="w-full max-w-md rounded-xl bg-white p-6 shadow-xl">
            <h3 className="mb-4 text-lg font-semibold text-ink-900">
              {editingTypeId !== null ? "Edit Type" : "Add New Type"}
            </h3>
            <div className="space-y-4">
              <div>
                <label className="mb-1 block text-sm font-medium text-ink-700">Type Name</label>
                <input
                  value={newTypeName}
                  onChange={(e) => setNewTypeName(e.target.value)}
                  className="w-full rounded-lg border border-ink-200 px-3 py-2 text-sm"
                  placeholder="Enter type name"
                />
              </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <button
                onClick={() => {
                  setShowAddType(false);
                  setEditingTypeId(null);
                  setNewTypeName("");
                }}
                className="rounded-lg border border-ink-200 px-4 py-2 text-sm font-medium text-ink-600 hover:bg-ink-50"
              >
                Cancel
              </button>
              <button
                onClick={handleSaveType}
                className="rounded-lg bg-brand-500 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-600"
              >
                {editingTypeId !== null ? "Update Type" : "Save Type"}
              </button>
            </div>
          </div>
        </div>
      )}

      {showAddSubtype && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 px-4">
          <div className="w-full max-w-lg rounded-xl bg-white p-6 shadow-xl">
            <h3 className="mb-4 text-lg font-semibold text-ink-900">
              {editingSubtypeId !== null ? "Edit Subtype" : "Add New Subtype"}
            </h3>
            <div className="grid gap-4">
              {editingSubtypeId !== null ? (
                <p className="text-sm text-ink-600">
                  Type: {allTypes.find((type) => type.id === newSubtypeTypeId)?.name || "Unavailable"}
                </p>
              ) : (
                <div>
                  <label className="mb-1 block text-sm font-medium text-ink-700">Type</label>
                  <select
                    value={newSubtypeTypeId || ""}
                    onChange={(e) => setNewSubtypeTypeId(Number(e.target.value))}
                    className="w-full rounded-lg border border-ink-200 px-3 py-2 text-sm"
                  >
                    <option value="">Select Type</option>
                    {allTypes
                      .filter((type) => type.department_id === selectedDept && isActive(type.is_active))
                      .map((type) => (
                        <option key={type.id} value={type.id}>{type.name}</option>
                      ))}
                  </select>
                </div>
              )}
              <div>
                <label className="mb-1 block text-sm font-medium text-ink-700">Subtype Name</label>
                <input
                  value={newSubtypeName}
                  onChange={(e) => setNewSubtypeName(e.target.value)}
                  className="w-full rounded-lg border border-ink-200 px-3 py-2 text-sm"
                  placeholder="Enter subtype name"
                />
              </div>
              <div className="grid grid-cols-3 gap-3">
                <label className="flex items-center gap-2 rounded-lg border border-ink-200 px-3 py-2 text-sm">
                  <input
                    type="checkbox"
                    checked={newSubtypeHasDescription}
                    onChange={(e) => setNewSubtypeHasDescription(e.target.checked)}
                    className="h-4 w-4 rounded border-ink-300 text-brand-600 focus:ring-brand-500"
                  />
                  Description
                </label>
                <label className="flex items-center gap-2 rounded-lg border border-ink-200 px-3 py-2 text-sm">
                  <input
                    type="checkbox"
                    checked={newSubtypeHasQuantity}
                    onChange={(e) => setNewSubtypeHasQuantity(e.target.checked)}
                    className="h-4 w-4 rounded border-ink-300 text-brand-600 focus:ring-brand-500"
                  />
                  Quantity
                </label>
                <label className="flex items-center gap-2 rounded-lg border border-ink-200 px-3 py-2 text-sm">
                  <input
                    type="checkbox"
                    checked={newSubtypeHasDuration}
                    onChange={(e) => setNewSubtypeHasDuration(e.target.checked)}
                    className="h-4 w-4 rounded border-ink-300 text-brand-600 focus:ring-brand-500"
                  />
                  Duration
                </label>
              </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <button
                onClick={() => {
                  setShowAddSubtype(false);
                  setEditingSubtypeId(null);
                  setNewSubtypeName("");
                  setNewSubtypeTypeId(null);
                  setNewSubtypeHasQuantity(true);
                  setNewSubtypeHasDuration(true);
                  setNewSubtypeHasDescription(false);
                }}
                className="rounded-lg border border-ink-200 px-4 py-2 text-sm font-medium text-ink-600 hover:bg-ink-50"
              >
                Cancel
              </button>
              <button
                onClick={handleSaveSubtype}
                className="rounded-lg bg-brand-500 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-600"
              >
                {editingSubtypeId !== null ? "Update Subtype" : "Save Subtype"}
              </button>
            </div>
          </div>
        </div>
      )}
    </AppShell>
  );
}
